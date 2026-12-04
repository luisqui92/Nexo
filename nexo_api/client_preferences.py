"""Revision-safe client preferences and indexed, tenant-scoped property matching."""
import math
import re
import accounts
import crm_repository
from .client_write import writer_context
from .postgres import DatabaseUnavailable

ID=re.compile(r'[A-Za-z0-9_-]{1,128}')
OPTIONS={'intent':('Venta','Alquiler'),
         'propertyType':('Departamento','Casa','Terreno','Oficina','Local comercial'),
         'currency':('USD','BOB')}
FIELDS=set(OPTIONS)|{'budget','bedrooms','zones','needs'}

def validate_preferences(patch):
    if not isinstance(patch,dict) or not patch or set(patch)-FIELDS:
        raise ValueError('Preferencias inválidas')
    out={}
    for k,v in patch.items():
        if k in ('zones','needs'):
            max_len=180 if k=='zones' else 300
            if not isinstance(v,list) or len(v)>30 or any(not isinstance(x,str) or not 1<=len(x.strip())<=max_len or '\x00' in x for x in v):
                raise ValueError('Lista inválida')
            v=list(dict.fromkeys(x.strip() for x in v))
        elif v is None and k!='currency':
            pass
        elif k in OPTIONS:
            if v not in OPTIONS[k]: raise ValueError('Opción inválida')
        elif k=='budget':
            if type(v) not in (int,float) or not .01<=v<=1e12 or not math.isfinite(v): raise ValueError('Presupuesto inválido')
        elif type(v) is not int or not 0<=v<=30:
            raise ValueError('Dormitorios inválidos')
        out[k]=v
    return out

def preference_record(pool,headers,rid,payload):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    if not ID.fullmatch(rid): raise accounts.AccessError('Registro no encontrado',404)
    token=accounts.token_from(headers)
    if not token or len(token)>256: raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    if set(payload)!={'revision','patch'} or type(payload['revision']) is not int or not 1<=payload['revision']<2**63-1:
        raise ValueError('Versión inválida')
    patch=validate_preferences(payload['patch'])
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_client_writer')
            return conn.execute('SELECT nexo.edit_client_preferences(%s,%s,%s,%s)',
                (accounts.token_hash(token),rid,payload['revision'],Jsonb(patch))).fetchone()[0]
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión para abrir tu panel.'),'NX404':(404,'Registro no encontrado'),
                'NX400':(400,'Revisá las preferencias y la moneda.'),'NX409':(409,'El expediente cambió. Volvé a cargarlo.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate];raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None

# Fixed SQL fragments only; all user data is passed as parameters.
# Every criterion is a three-valued predicate: NULL means insufficient property data.
CRITERIA={
 'intent':("NULLIF(body->>'operation','')=%s",'Operación solicitada'),
 'propertyType':("NULLIF(body->>'type','')=%s",'Tipo de inmueble'),
 'budget':("""CASE WHEN NULLIF(body->>'currency','') IS NULL THEN NULL
                 WHEN body->>'currency'<>%s THEN false
                 WHEN jsonb_typeof(body->'price')='number' THEN
                      CASE WHEN (body->>'price')::numeric>0 THEN (body->>'price')::numeric<=%s ELSE NULL END
                 ELSE NULL END""",'Presupuesto en la misma moneda'),
 'bedrooms':("""CASE WHEN jsonb_typeof(body->'bedrooms')='number' THEN
                 CASE WHEN (body->>'bedrooms')::numeric BETWEEN 0 AND 30
                   AND trunc((body->>'bedrooms')::numeric)=(body->>'bedrooms')::numeric
                 THEN (body->>'bedrooms')::numeric >= %s ELSE NULL END ELSE NULL END""",'Dormitorios mínimos'),
 'zones':("lower(NULLIF(btrim(body->>'zone'),''))=ANY(%s::text[])",'Zona solicitada')
}

def stored_criteria(body):
    raw={k:body[k] for k in FIELDS if k in body}
    # Empty legacy fields mean unspecified. Never coerce malformed numeric or currency data.
    for k in ('intent','propertyType','budget','bedrooms'):
        if raw.get(k)=='': raw[k]=None
    for k in ('zones','needs'):
        if raw.get(k) is None: raw[k]=[]
    if raw.get('budget') is None and raw.get('currency') in (None,''): raw.pop('currency',None)
    try: p=validate_preferences(raw) if raw else {}
    except ValueError: raise accounts.AccessError('Revisá las preferencias guardadas antes de buscar.',409) from None
    if p.get('budget') is not None and p.get('currency') not in ('USD','BOB'):
        raise accounts.AccessError('Confirmá la moneda del presupuesto antes de buscar.',409)
    return p

def matching_page(pool,headers,rid,limit=25,after='',mode='compatible'):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    if not ID.fullmatch(rid): raise accounts.AccessError('Registro no encontrado',404)
    limit,after=crm_repository.page_parameters({'limit':[str(limit)],'after':[after]})
    if mode not in ('compatible','all'): raise ValueError('Modo inválido')
    try:
        with pool.connection() as conn,conn.transaction():
            # A consistent read snapshot for both client and available properties.
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_crm_reader')
            token=accounts.token_from(headers)
            if not token or len(token)>256: raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
            ident=conn.execute('SELECT user_id,workspace_id,user_role FROM nexo.resolve_crm_session(%s)',(accounts.token_hash(token),)).fetchone()
            if ident is None: raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
            uid,wid,role=ident
            conn.execute("SELECT set_config('nexo.user_id',%s,true),set_config('nexo.workspace_id',%s,true),set_config('nexo.user_role',%s,true)",ident)
            row=conn.execute("SELECT body,revision FROM nexo.records WHERE id=%s AND workspace_id=%s AND kind='clients'",(rid,wid)).fetchone()
            if row is None: raise accounts.AccessError('Registro no encontrado',404)
            preferences=stored_criteria(row[0])
            keys=[]; expressions=[]; args=[]
            for k,(expr,label) in CRITERIA.items():
                v=preferences.get(k)
                if v is None or v==[]: continue
                keys.append(k);expressions.append(expr+' AS check_'+str(len(keys)))
                args.extend([preferences['currency'],v] if k=='budget' else [[z.lower() for z in v]] if k=='zones' else [v])
            columns=(','+','.join(expressions)) if expressions else ''
            scope=""
            scoped_args=[wid,after]
            if role=='advisor':
                scope=" AND jsonb_typeof(body->'advisorIds')='array' AND (body->'advisorIds') ? %s"
                scoped_args.append(uid)
            query=("SELECT * FROM (SELECT id,body"+columns+" FROM nexo.records "
                   "WHERE workspace_id=%s AND kind='properties' AND body->>'status'='Disponible' AND id COLLATE \"C\">%s"+scope+") q")
            if mode=='compatible' and keys:
                query+=' WHERE '+' AND '.join('check_'+str(i)+' IS TRUE' for i in range(1,len(keys)+1))
            query+=' ORDER BY id COLLATE "C" LIMIT %s'
            records=conn.execute(query,(*args,*scoped_args,limit+1)).fetchall()
            items=[]
            for record in records[:limit]:
                _,body,*checks=record
                user={'id':uid,'workspaceId':wid,'role':role}
                obj={**body,'workspaceId':wid}
                if not accounts.can_access(conn,user,'properties',obj): raise accounts.AccessError('Acceso no autorizado',403)
                reasons=[];missing=[];unknown=[]
                for k,ok in zip(keys,checks):
                    label=CRITERIA[k][1]
                    (reasons if ok is True else missing if ok is False else unknown).append(label)
                items.append({'property':obj,'reasons':reasons,'missing':missing,'unknown':unknown,
                              'compatible':bool(keys) and not missing and not unknown})
            return {'items':items,'limit':limit,'nextCursor':records[limit-1][0] if len(records)>limit else None,
                    'clientRevision':row[1],'criteria':keys,'unassessedPreferences':preferences.get('needs',[]),
                    'mode':mode}
    except (psycopg.Error,PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
