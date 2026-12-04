"""Local laboratory FastAPI entry point. The legacy HTTP server remains active."""
from contextlib import asynccontextmanager

import base64
import hmac
import json
import sqlite3
from pathlib import Path

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

import accounts
import crm_repository
from .persistence import read_snapshot
from .postgres import authenticated_page, DatabaseUnavailable
from .pool import build_pool


def create_app(db_path=None, *, postgres_dsn=None, basic_password=None,
               pool_max_size=4, pool_timeout=2.0, enable_client_writes=False, media_store=None, enable_agent_auth=False, enable_manager_auth=False, enable_marketplace=False):
    if (db_path is None) == (postgres_dsn is None):
        raise ValueError('Configure exactly one laboratory database')
    if (enable_agent_auth or enable_manager_auth) and postgres_dsn is None:
        raise ValueError('Agent authentication requires PostgreSQL laboratory')
    if enable_client_writes and postgres_dsn is None:
        raise ValueError('Client writes require PostgreSQL laboratory')
    if enable_marketplace and not enable_client_writes:
        raise ValueError('Marketplace requires PostgreSQL write laboratory')
    if media_store is not None and not enable_client_writes:
        raise ValueError('Media transfers require the PostgreSQL write laboratory')
    path = Path(db_path) if db_path is not None else None
    @asynccontextmanager
    async def lifespan(app):
        if postgres_dsn is None:
            yield
            return
        pool = build_pool(postgres_dsn, max_size=pool_max_size, timeout=pool_timeout)
        try:
            await run_in_threadpool(pool.open, wait=True, timeout=10)
            app.state.pg_pool = pool
            yield
        finally:
            app.state.pg_pool = None
            await run_in_threadpool(pool.close)

    app = FastAPI(title='Nexo Core v2 (laboratorio)', docs_url=None,
                  redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.pg_pool = None
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost', '127.0.0.1'])

    @app.middleware('http')
    async def secure_response(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    def error(status, message, headers=None):
        return JSONResponse({'error': message}, status_code=status, headers=headers)

    def basic_allowed(request):
        if basic_password:
            try:
                scheme, encoded = request.headers.get('Authorization', '').split(' ', 1)
                supplied = base64.b64decode(encoded, validate=True).split(b':', 1)[1]
                valid = scheme.lower() == 'basic' and hmac.compare_digest(supplied, basic_password.encode())
            except (ValueError, IndexError):
                valid = False
            if not valid:
                return False
        return True

    @app.get('/healthz')
    def health():
        return {'ok': True}

    @app.get('/readyz')
    def ready():
        if postgres_dsn is not None:
            pool = app.state.pg_pool
            if pool is None:
                return error(503, 'Datos temporalmente no disponibles')
            try:
                with pool.connection() as conn:
                    conn.execute('SELECT 1')
            except Exception:
                return error(503, 'Datos temporalmente no disponibles')
        else:
            try:
                with read_snapshot(path) as conn:
                    conn.execute('SELECT 1 FROM workspaces LIMIT 1')
            except (sqlite3.Error, OSError):
                return error(503, 'Datos temporalmente no disponibles')
        return {'ok': True}

    @app.get('/api/v2/crm/{kind}')
    def list_crm(kind: str, request: Request):
        if not basic_allowed(request):
            return error(401, 'Acceso no autorizado', {'WWW-Authenticate': 'Basic realm="Nexo"'})
        try:
            params = {}
            for key, value in request.query_params.multi_items():
                params.setdefault(key, []).append(value)
            if postgres_dsn is not None:
                pool = app.state.pg_pool
                if pool is None:
                    return error(503, 'Datos temporalmente no disponibles')
                return authenticated_page(pool, request.headers, kind, params)
            with read_snapshot(path) as conn:
                user = accounts.current_user(conn, request.headers)
                if not user:
                    return error(401, 'Iniciá sesión para abrir tu panel.')
                if kind not in crm_repository.KINDS:
                    return error(404, 'Ruta no encontrada')
                limit, after = crm_repository.page_parameters(params)
                return crm_repository.page(conn, user, kind, limit, after)
        except accounts.AccessError as exc:
            return error(exc.status, str(exc))
        except ValueError:
            return error(400, 'Consulta inválida')
        except (sqlite3.Error, OSError, DatabaseUnavailable):
            # Never expose DB paths, queries, or private row contents.
            return error(503, 'Datos temporalmente no disponibles')

    if enable_agent_auth or enable_manager_auth:
        import asyncio
        from . import agent_auth
        login_slots=asyncio.Semaphore(2)

        def auth_gate(request):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            if app.state.pg_pool is None:
                return error(503,'Datos temporalmente no disponibles')
            origin=request.headers.get('Origin')
            if origin and origin!=f'{request.url.scheme}://{request.url.netloc}':
                return error(403,'Origen no autorizado')

        async def login_route(request: Request,manager=False):
            denied=auth_gate(request)
            if denied is not None: return denied
            if request.headers.get('Content-Type','').split(';')[0].strip().lower()!='application/json':
                return error(415,'Formato no permitido')
            if login_slots.locked(): return error(429,'Demasiados accesos simultáneos')
            async with login_slots:
                try:
                    raw=bytearray()
                    async with asyncio.timeout(10):
                        async for chunk in request.stream():
                            if len(raw)+len(chunk)>4096: return error(413,'Solicitud demasiado grande')
                            raw.extend(chunk)
                    body=json.loads(raw)
                    if not isinstance(body,dict): raise ValueError()
                    user,token=await run_in_threadpool(agent_auth.login,app.state.pg_pool,body,manager=manager)
                    return JSONResponse({'user':user},headers={'Set-Cookie':agent_auth.cookie(token)})
                except (ValueError,UnicodeError): return error(400,'Datos de acceso inválidos')
                except TimeoutError: return error(408,'Solicitud incompleta')
                except accounts.AccessError as exc: return error(exc.status,str(exc))
                except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        def profile_route(request,manager=False):
            denied=auth_gate(request)
            if denied is not None: return denied
            try: return {'user':agent_auth.profile(app.state.pg_pool,request.headers,manager=manager)}
            except accounts.AccessError as exc: return error(exc.status,str(exc))
            except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        def logout_route(request,manager=False):
            denied=auth_gate(request)
            if denied is not None: return denied
            try:
                return JSONResponse(agent_auth.logout(app.state.pg_pool,request.headers,manager=manager),
                                    headers={'Set-Cookie':agent_auth.cookie('')})
            except accounts.AccessError as exc: return error(exc.status,str(exc))
            except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        async def security_route(request,manager=False,change=False):
            denied=auth_gate(request)
            if denied is not None: return denied
            if request.headers.get('Content-Type','').split(';')[0].strip().lower()!='application/json':
                return error(415,'Formato no permitido')
            if login_slots.locked(): return error(429,'Demasiadas solicitudes simultáneas')
            async with login_slots:
                try:
                    raw=bytearray()
                    async with asyncio.timeout(10):
                        async for chunk in request.stream():
                            if len(raw)+len(chunk)>4096: return error(413,'Solicitud demasiado grande')
                            raw.extend(chunk)
                    body=json.loads(raw)
                    result=await run_in_threadpool(agent_auth.account_security,app.state.pg_pool,request.headers,body,manager=manager,change=change)
                    return JSONResponse(result,headers={'Set-Cookie':agent_auth.cookie('')})
                except (ValueError,UnicodeError): return error(400,'Datos inválidos')
                except TimeoutError: return error(408,'Solicitud incompleta')
                except accounts.AccessError as exc: return error(exc.status,str(exc))
                except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        if enable_agent_auth:
            @app.post('/api/v2/auth/agent-password')
            async def agent_password(request: Request):
                return await security_route(request,change=True)
            @app.post('/api/v2/auth/agent-logout-all')
            async def agent_logout_all(request: Request):
                return await security_route(request)
            @app.post('/api/v2/auth/agent-login')
            async def agent_login(request: Request):
                return await login_route(request)
            @app.get('/api/v2/auth/agent-me')
            def agent_me(request: Request):
                return profile_route(request)
            @app.post('/api/v2/auth/agent-logout')
            def agent_logout(request: Request):
                return logout_route(request)

        if enable_manager_auth:
            from . import manager_team
            @app.post('/api/v2/auth/manager-password')
            async def manager_password(request: Request):
                return await security_route(request,manager=True,change=True)
            @app.post('/api/v2/auth/manager-logout-all')
            async def manager_logout_all(request: Request):
                return await security_route(request,manager=True)
            @app.post('/api/v2/auth/manager-login')
            async def manager_login(request: Request):
                return await login_route(request,True)
            @app.get('/api/v2/auth/manager-me')
            def manager_me(request: Request):
                return profile_route(request,True)
            @app.post('/api/v2/auth/manager-logout')
            def manager_logout(request: Request):
                return logout_route(request,True)

            @app.get('/api/v2/team/advisors')
            def advisors(request: Request,after: str='',limit: int=25):
                denied=auth_gate(request)
                if denied is not None: return denied
                try: return manager_team.list_team(app.state.pg_pool,request.headers,after,limit)
                except accounts.AccessError as exc: return error(exc.status,str(exc))
                except ValueError: return error(400,'Datos inválidos')
                except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

            async def team_change(request,rid=None,reset=False):
                denied=auth_gate(request)
                if denied is not None: return denied
                if request.headers.get('Content-Type','').split(';')[0].strip().lower()!='application/json':
                    return error(415,'Formato no permitido')
                if login_slots.locked(): return error(429,'Demasiadas solicitudes simultáneas')
                async with login_slots:
                    try:
                        raw=bytearray()
                        async with asyncio.timeout(10):
                            async for chunk in request.stream():
                                if len(raw)+len(chunk)>4096: return error(413,'Solicitud demasiado grande')
                                raw.extend(chunk)
                        body=json.loads(raw)
                        if not isinstance(body,dict): raise ValueError()
                        if rid is None:
                            item=await run_in_threadpool(manager_team.add_advisor,app.state.pg_pool,request.headers,body)
                            return JSONResponse({'item':item},status_code=201)
                        item=await run_in_threadpool(manager_team.change_advisor,app.state.pg_pool,request.headers,rid,body,reset=reset)
                        return {'item':item}
                    except (ValueError,UnicodeError): return error(400,'Datos inválidos')
                    except TimeoutError: return error(408,'Solicitud incompleta')
                    except accounts.AccessError as exc: return error(exc.status,str(exc))
                    except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

            @app.post('/api/v2/team/advisors')
            async def add_advisor(request: Request):
                return await team_change(request)
            @app.patch('/api/v2/team/advisors/{rid}/status')
            async def advisor_status(rid: str,request: Request):
                return await team_change(request,rid)
            @app.post('/api/v2/team/advisors/{rid}/password')
            async def advisor_password(rid: str,request: Request):
                return await team_change(request,rid,True)

    if enable_client_writes:
        from .client_write import client_record
        from .client_create import create_client
        from .client_assignment import transfer_client
        from .property_write import property_record
        from .property_create import create_property
        from .property_relationships import update_relationships
        from .visit_write import visit_request
        from .visit_confirmation import confirm_visit
        from .operation_write import operation_request
        from .event_write import event_request
        from .analysis_queue import analysis_request
        from .ai_usage import read_usage
        from .media_intents import media_request

        def execute_client(request, rid, patch=None, revision=None):
            if not basic_allowed(request):
                return error(401, 'Acceso no autorizado', {'WWW-Authenticate': 'Basic realm="Nexo"'})
            pool = app.state.pg_pool
            if pool is None:
                return error(503, 'Datos temporalmente no disponibles')
            try:
                return client_record(pool, request.headers, rid, patch, revision)
            except accounts.AccessError as exc:
                return error(exc.status, str(exc))
            except ValueError:
                return error(400, 'Datos inválidos')
            except DatabaseUnavailable:
                return error(503, 'Datos temporalmente no disponibles')

        @app.get('/api/v2/crm/clients/{rid}')
        def read_client(rid: str, request: Request):
            return execute_client(request, rid)

        async def mutation_body(request,max_bytes=16384):
            origin = request.headers.get('Origin')
            if origin and origin != f'{request.url.scheme}://{request.url.netloc}':
                return error(403, 'Origen no autorizado')
            if request.headers.get('Content-Type','').split(';')[0].strip().lower() != 'application/json':
                return error(415, 'Formato no permitido')
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > max_bytes:
                    return error(413, 'Solicitud demasiado grande')
                raw.extend(chunk)
            try:
                body = json.loads(raw)
                if not isinstance(body,dict):
                    raise ValueError()
                return body
            except (ValueError, UnicodeError):
                return error(400, 'Datos inválidos')

        @app.patch('/api/v2/crm/clients/{rid}')
        async def update_client(rid: str, request: Request):
            body = await mutation_body(request)
            if isinstance(body, JSONResponse):
                return body
            if set(body) != {'revision','patch'} or not isinstance(body['patch'],dict):
                return error(400, 'Datos inválidos')
            return await run_in_threadpool(execute_client,request,rid,body['patch'],body['revision'])

        from .dashboard import read_dashboard

        def dashboard(request,**kwargs):
            if not basic_allowed(request): return error(401,'Acceso no autorizado')
            pool=app.state.pg_pool
            if pool is None: return error(503,'Datos temporalmente no disponibles')
            try: return read_dashboard(pool,request.headers,**kwargs)
            except accounts.AccessError as exc: return error(exc.status,str(exc))
            except ValueError: return error(400,'Datos inválidos')
            except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        @app.get('/api/v2/reports/commercial')
        def commercial_report(request: Request,advisor: str=None):
            return dashboard(request,report=True,advisor=advisor)

        @app.get('/api/v2/subscription')
        def subscription(request: Request):
            return dashboard(request,subscription=True)

        @app.get('/api/v2/notifications')
        def actionable_inbox(request: Request,limit: int=25,after: str=''):
            return dashboard(request,limit=limit,after=after)

        # Social inbox is manual capture only, not a public webhook or transport.
        if enable_manager_auth:
            from . import social
            def social_call(request,fn,*args):
                denied=auth_gate(request)
                if denied is not None: return denied
                try: return fn(app.state.pg_pool,request.headers,*args)
                except accounts.AccessError as exc: return error(exc.status,str(exc))
                except ValueError: return error(400,'Datos inválidos')
                except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

            @app.get('/api/v2/social/inbox')
            def social_page(request: Request,after: str='',limit: int=25,status: str='pending'):
                return social_call(request,social.page,after,limit,status)

            @app.post('/api/v2/social/inbox')
            async def social_capture(request: Request):
                body=await mutation_body(request)
                if isinstance(body,JSONResponse): return body
                return await run_in_threadpool(social_call,request,social.capture,body)

            @app.post('/api/v2/social/inbox/{rid}/handled')
            async def social_handle(rid: str,request: Request):
                body=await mutation_body(request)
                if isinstance(body,JSONResponse): return body
                return await run_in_threadpool(social_call,request,social.handle,rid,body)

        from .client_preferences import preference_record,matching_page

        def execute_preferences(request,rid,payload=None,**kwargs):
            if not basic_allowed(request): return error(401,'Acceso no autorizado')
            pool=app.state.pg_pool
            if pool is None: return error(503,'Datos temporalmente no disponibles')
            try:
                if payload is not None: return preference_record(pool,request.headers,rid,payload)
                return matching_page(pool,request.headers,rid,**kwargs)
            except accounts.AccessError as exc: return error(exc.status,str(exc))
            except ValueError: return error(400,'Datos inválidos')
            except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        @app.patch('/api/v2/crm/clients/{rid}/preferences')
        async def update_preferences(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse): return body
            return await run_in_threadpool(execute_preferences,request,rid,body)

        @app.get('/api/v2/crm/clients/{rid}/matches')
        def client_matches(rid: str,request: Request,limit: int=25,after: str='',mode: str='compatible'):
            return execute_preferences(request,rid,limit=limit,after=after,mode=mode)

        if enable_marketplace:
            from .marketplace import call as marketplace_call

            def market(request,action,**kwargs):
                if not basic_allowed(request): return error(401,'Acceso no autorizado')
                pool=app.state.pg_pool
                if pool is None: return error(503,'Datos temporalmente no disponibles')
                try: return marketplace_call(pool,request.headers,action,**kwargs)
                except accounts.AccessError as exc: return error(exc.status,str(exc))
                except ValueError: return error(400,'Datos inválidos')
                except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

            @app.get('/api/v2/marketplace/listings')
            def public_listings(request: Request,limit: int=25,after: str='',city: str='',operation: str='',type: str='',currency: str=''):
                filters={k:v for k,v in dict(city=city,operation=operation,type=type,currency=currency).items() if v}
                return market(request,'catalog',limit=limit,after=after,filters=filters)

            @app.get('/api/v2/marketplace/listings/{rid}')
            def public_listing(rid: str,request: Request):
                return market(request,'detail',rid=rid)

            @app.post('/api/v2/marketplace/listings/{rid}/inquiries')
            async def public_inquiry(rid: str,request: Request):
                body=await mutation_body(request,max_bytes=8192)
                if isinstance(body,JSONResponse): return body
                return await run_in_threadpool(market,request,'inquiry',rid=rid,body=body,key=request.headers.get('Idempotency-Key'))

            @app.get('/api/v2/marketplace/manage/properties/{rid}')
            def manager_listing(rid: str,request: Request):
                return market(request,'get',rid=rid)

            @app.put('/api/v2/marketplace/manage/properties/{rid}')
            async def save_listing(rid: str,request: Request):
                body=await mutation_body(request)
                if isinstance(body,JSONResponse): return body
                return await run_in_threadpool(market,request,'save',rid=rid,body=body)

            @app.get('/api/v2/marketplace/manage/inquiries')
            def manager_inquiries(request: Request,limit: int=25,after: str=''):
                return market(request,'inbox',limit=limit,after=after)

            @app.get('/api/v2/marketplace/manage/inquiries/{rid}/candidates')
            def inquiry_candidates(rid: str,request: Request,limit: int=25,after: str=''):
                return market(request,'candidates',rid=rid,limit=limit,after=after)

            @app.post('/api/v2/marketplace/manage/inquiries/{rid}/review')
            async def review_inquiry(rid: str,request: Request):
                body=await mutation_body(request,max_bytes=4096)
                if isinstance(body,JSONResponse): return body
                return await run_in_threadpool(market,request,'review',rid=rid,body=body)

        @app.post('/api/v2/crm/clients')
        async def add_client(request: Request):
            if not basic_allowed(request):
                return error(401, 'Acceso no autorizado', {'WWW-Authenticate': 'Basic realm="Nexo"'})
            body = await mutation_body(request)
            if isinstance(body, JSONResponse):
                return body
            pool = app.state.pg_pool
            if pool is None:
                return error(503, 'Datos temporalmente no disponibles')
            try:
                result, created = await run_in_threadpool(
                    create_client,pool,request.headers,request.headers.get('Idempotency-Key'),body)
                return JSONResponse(result,status_code=201 if created else 200)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        @app.post('/api/v2/crm/clients/{rid}/assignment')
        async def assign_client(rid: str, request: Request):
            if not basic_allowed(request):
                return error(401, 'Acceso no autorizado', {'WWW-Authenticate': 'Basic realm="Nexo"'})
            body = await mutation_body(request)
            if isinstance(body, JSONResponse):
                return body
            pool = app.state.pg_pool
            if pool is None:
                return error(503, 'Datos temporalmente no disponibles')
            try:
                return await run_in_threadpool(transfer_client,pool,request.headers,rid,body)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        def execute_property(request,rid,payload=None):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                return property_record(pool,request.headers,rid,payload)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        @app.get('/api/v2/crm/properties/{rid}')
        def read_property(rid: str,request: Request):
            return execute_property(request,rid)

        @app.patch('/api/v2/crm/properties/{rid}')
        async def update_property(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_property,request,rid,body)

        @app.post('/api/v2/crm/properties')
        async def add_property(request: Request):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                result,created=await run_in_threadpool(create_property,pool,request.headers,request.headers.get('Idempotency-Key'),body)
                return JSONResponse(result,status_code=201 if created else 200)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        @app.post('/api/v2/crm/properties/{rid}/relationships')
        async def property_relationships(rid: str,request: Request):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                return await run_in_threadpool(update_relationships,pool,request.headers,rid,body)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        def execute_visit(request,rid=None,key=None,payload=None):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                result,created=visit_request(pool,request.headers,rid=rid,key=key,payload=payload)
                return JSONResponse(result,status_code=201 if created else 200)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        @app.get('/api/v2/crm/visits/{rid}')
        def read_visit(rid: str,request: Request):
            return execute_visit(request,rid)

        @app.post('/api/v2/crm/visits')
        async def add_visit(request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_visit,request,None,request.headers.get('Idempotency-Key'),body)

        @app.patch('/api/v2/crm/visits/{rid}')
        async def update_visit(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_visit,request,rid,None,body)

        from .recording import recording_request

        async def recording_change(rid,request,link=False):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            body=await mutation_body(request)
            if isinstance(body,JSONResponse): return body
            pool=app.state.pg_pool
            if pool is None: return error(503,'Datos temporalmente no disponibles')
            try: return await run_in_threadpool(recording_request,pool,request.headers,rid,body,link=link)
            except accounts.AccessError as exc: return error(exc.status,str(exc))
            except ValueError: return error(400,'Datos inválidos')
            except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        @app.post('/api/v2/crm/visits/{rid}/recording-consent')
        async def recording_consent(rid: str,request: Request):
            return await recording_change(rid,request)

        @app.post('/api/v2/crm/visits/{rid}/audio')
        async def link_audio(rid: str,request: Request):
            return await recording_change(rid,request,True)

        @app.post('/api/v2/crm/visits/{rid}/confirm')
        async def confirm_visit_route(rid: str,request: Request):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                return await run_in_threadpool(confirm_visit,pool,request.headers,rid,body)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        def execute_operation(request,rid=None,key=None,payload=None):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                result,created=operation_request(pool,request.headers,rid=rid,key=key,payload=payload)
                return JSONResponse(result,status_code=201 if created else 200)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        @app.get('/api/v2/crm/operations/{rid}')
        def read_operation(rid: str,request: Request):
            return execute_operation(request,rid)

        @app.post('/api/v2/crm/operations')
        async def add_operation(request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_operation,request,None,request.headers.get('Idempotency-Key'),body)

        @app.patch('/api/v2/crm/operations/{rid}')
        async def update_operation(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_operation,request,rid,None,body)

        def execute_event(request,rid=None,key=None,payload=None):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                result,created=event_request(pool,request.headers,rid=rid,key=key,payload=payload)
                return JSONResponse(result,status_code=201 if created else 200)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        @app.get('/api/v2/crm/events/{rid}')
        def read_event(rid: str,request: Request):
            return execute_event(request,rid)

        @app.post('/api/v2/crm/events')
        async def add_event(request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_event,request,None,request.headers.get('Idempotency-Key'),body)

        @app.patch('/api/v2/crm/events/{rid}')
        async def update_event(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_event,request,rid,None,body)

        def execute_analysis(request,rid,job_id=None,payload=None):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                result,status=analysis_request(pool,request.headers,rid,job_id=job_id,payload=payload)
                return JSONResponse(result,status_code=status)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        from .transcription_queue import transcription_request

        def execute_transcription(rid,request,**kwargs):
            if not basic_allowed(request): return error(401,'Acceso no autorizado')
            pool=app.state.pg_pool
            if pool is None: return error(503,'Datos temporalmente no disponibles')
            try:
                item,status=transcription_request(pool,request.headers,rid,**kwargs)
                return JSONResponse(item,status_code=status)
            except accounts.AccessError as exc: return error(exc.status,str(exc))
            except ValueError: return error(400,'Datos inválidos')
            except DatabaseUnavailable: return error(503,'Datos temporalmente no disponibles')

        @app.post('/api/v2/crm/visits/{rid}/transcription-jobs')
        async def enqueue_transcription(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse): return body
            return await run_in_threadpool(execute_transcription,rid,request,payload=body)

        @app.post('/api/v2/crm/visits/{rid}/transcription-jobs/{job_id}/review')
        async def review_transcription(rid: str,job_id: str,request: Request):
            body=await mutation_body(request,max_bytes=65536)
            if isinstance(body,JSONResponse): return body
            return await run_in_threadpool(execute_transcription,rid,request,job_id=job_id,payload=body,review=True)

        @app.get('/api/v2/crm/visits/{rid}/transcription-jobs/{job_id}')
        def read_transcription(rid: str,job_id: str,request: Request):
            return execute_transcription(rid,request,job_id=job_id)

        @app.post('/api/v2/crm/visits/{rid}/analysis-jobs')
        async def enqueue_analysis(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_analysis,request,rid,None,body)

        @app.get('/api/v2/crm/visits/{rid}/analysis-jobs/{job_id}')
        def read_analysis(rid: str,job_id: str,request: Request):
            return execute_analysis(request,rid,job_id)

        @app.get('/api/v2/ai/usage')
        def ai_usage(request: Request):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                return read_usage(pool,request.headers)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        def execute_media(request,**kwargs):
            if not basic_allowed(request):
                return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
            pool=app.state.pg_pool
            if pool is None:
                return error(503,'Datos temporalmente no disponibles')
            try:
                item,status=media_request(pool,request.headers,**kwargs)
                return JSONResponse(item,status_code=status)
            except accounts.AccessError as exc:
                return error(exc.status,str(exc))
            except ValueError:
                return error(400,'Datos inválidos')
            except DatabaseUnavailable:
                return error(503,'Datos temporalmente no disponibles')

        @app.get('/api/v2/media/records/{rid}/uploads')
        def list_media(rid: str,request: Request,after: str='',limit: int=25):
            return execute_media(request,rid=rid,list_page=(after,limit))

        @app.post('/api/v2/media/records/{rid}/uploads')
        async def reserve_media(rid: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            return await run_in_threadpool(execute_media,request,rid=rid,key=request.headers.get('Idempotency-Key'),payload=body)

        @app.get('/api/v2/media/uploads/{upload_id}')
        def read_media(upload_id: str,request: Request):
            return execute_media(request,upload_id=upload_id)

        @app.post('/api/v2/media/uploads/{upload_id}/cancel')
        async def cancel_media(upload_id: str,request: Request):
            body=await mutation_body(request)
            if isinstance(body,JSONResponse):
                return body
            if body!={}:
                return error(400,'Datos inválidos')
            return await run_in_threadpool(execute_media,request,upload_id=upload_id,cancel=True)

        if media_store is not None:
            import asyncio
            import tempfile
            from .media_transfer import storage_request
            from .object_store import IntegrityError,CHUNK
            from starlette.responses import StreamingResponse
            from urllib.parse import quote
            upload_slots=asyncio.Semaphore(2)
            download_slots=asyncio.Semaphore(2)

            @app.put('/api/v2/media/uploads/{upload_id}/content')
            async def upload_content(upload_id: str,request: Request):
                if not basic_allowed(request):
                    return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
                origin=request.headers.get('Origin')
                if origin and origin!=f'{request.url.scheme}://{request.url.netloc}':
                    return error(403,'Origen no autorizado')
                if upload_slots.locked():
                    return error(429,'Demasiadas cargas simultáneas')
                async with upload_slots:
                    pool=app.state.pg_pool
                    if pool is None:
                        return error(503,'Datos temporalmente no disponibles')
                    try:
                        target=await run_in_threadpool(storage_request,pool,request.headers,upload_id)
                        if request.headers.get('Content-Type','').split(';')[0].strip().lower()!=target['mime']:
                            return error(415,'Formato no permitido')
                        declared=request.headers.get('Content-Length')
                        if declared is not None and (not declared.isascii() or not declared.isdecimal() or len(declared)>12 or int(declared)!=target['size']):
                            return error(400,'Tamaño incorrecto')
                        received=0
                        with tempfile.TemporaryFile() as source:
                            async with asyncio.timeout(180):
                                async for chunk in request.stream():
                                    received+=len(chunk)
                                    if received>target['size']:
                                        return error(413,'Archivo demasiado grande')
                                    await run_in_threadpool(source.write,chunk)
                            if received!=target['size']:
                                return error(400,'Tamaño incorrecto')
                            await run_in_threadpool(source.seek,0)
                            measured=await run_in_threadpool(media_store.put_verified,target['key'],source,target['size'],target['sha256'])
                        return await run_in_threadpool(storage_request,pool,request.headers,upload_id,measured=measured)
                    except accounts.AccessError as exc:
                        return error(exc.status,str(exc))
                    except IntegrityError:
                        return error(400,'Integridad inválida')
                    except TimeoutError:
                        return error(408,'Carga interrumpida')
                    except (OSError,DatabaseUnavailable):
                        return error(503,'Almacenamiento temporalmente no disponible')

            class PrivateDownload(StreamingResponse):
                def __init__(self,source,headers):
                    self.source=source
                    async def chunks():
                        while True:
                            chunk=await run_in_threadpool(source.read,CHUNK)
                            if not chunk:
                                break
                            yield chunk
                    super().__init__(chunks(),media_type='application/octet-stream',headers=headers)

                async def __call__(self,scope,receive,send):
                    try:
                        await super().__call__(scope,receive,send)
                    finally:
                        self.source.close()
                        download_slots.release()

            @app.get('/api/v2/media/uploads/{upload_id}/content')
            async def download_content(upload_id: str,request: Request):
                if not basic_allowed(request):
                    return error(401,'Acceso no autorizado',{'WWW-Authenticate':'Basic realm="Nexo"'})
                if download_slots.locked():
                    return error(429,'Demasiadas descargas simultáneas')
                await download_slots.acquire()
                source=None
                handed_off=False
                try:
                    pool=app.state.pg_pool
                    if pool is None:
                        return error(503,'Datos temporalmente no disponibles')
                    target=await run_in_threadpool(storage_request,pool,request.headers,upload_id,download=True)
                    source=tempfile.TemporaryFile()
                    measured=await run_in_threadpool(media_store.read_verified,target['key'],source,target['size'],target['sha256'])
                    if measured!=(target['size'],target['sha256']):
                        raise IntegrityError('Stored object integrity mismatch')
                    # Do not send any bytes before checking current permission again.
                    current=await run_in_threadpool(storage_request,pool,request.headers,upload_id,download=True)
                    if current!=target:
                        return error(409,'El archivo cambió')
                    await run_in_threadpool(source.seek,0)
                    response=PrivateDownload(source,{
                        'Content-Length':str(target['size']),
                        'Content-Disposition':"attachment; filename=\"archivo\"; filename*=UTF-8''"+quote(target['filename'],safe=''),
                        'Content-Security-Policy':"default-src 'none'; sandbox",
                        'X-Content-Type-Options':'nosniff','Cache-Control':'no-store',
                        'Accept-Ranges':'none'})
                    handed_off=True
                    return response
                except accounts.AccessError as exc:
                    return error(exc.status,str(exc))
                except (IntegrityError,OSError,DatabaseUnavailable):
                    return error(503,'Archivo temporalmente no disponible')
                finally:
                    if not handed_off:
                        if source is not None:
                            source.close()
                        download_slots.release()

    return app
