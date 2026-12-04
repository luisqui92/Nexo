"""Marketplace Core v2: explicit safe projections and restricted role calls."""
import hashlib
import json
import re
import accounts
import crm_repository
from .postgres import DatabaseUnavailable

ID=re.compile(r'[A-Za-z0-9_-]{1,128}')

def call(pool,headers,action,**kw):
    import psycopg
    from psycopg.types.json import Jsonb
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    public=action in ('catalog','detail','inquiry')
    token=None if public else accounts.token_from(headers)
    if not public and (not token or len(token)>256): raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    rid=kw.get('rid')
    if rid is not None and (not isinstance(rid,str) or not ID.fullmatch(rid)): raise accounts.AccessError('Registro no encontrado',404)
    if action in ('catalog','inbox','candidates'):
        limit,after=crm_repository.page_parameters({'limit':[str(kw.get('limit',25))],'after':[kw.get('after','')]})
    if action=='catalog':
        filters=kw.get('filters',{})
        if set(filters)-{'city','operation','type','currency'} or any(not isinstance(v,str) or not 1<=len(v)<=100 or '\x00' in v for v in filters.values()): raise ValueError('Filtros inválidos')
        if filters.get('currency','USD') not in ('USD','BOB'): raise ValueError('Moneda inválida')
    if action=='save':
        b=kw['body']
        if set(b)!={'propertyRevision','revision','publication'} or type(b['propertyRevision']) is not int or type(b['revision']) is not int or not 1<=b['propertyRevision']<2**63-1 or not 0<=b['revision']<2**63-1: raise ValueError('Revisión inválida')
        data=b['publication']
        if not isinstance(data,dict) or data.get('status') not in ('draft','published','paused'): raise ValueError('Estado inválido')
        if data['status']=='paused':
            if set(data)!={'status'}: raise ValueError('Datos inválidos')
        else:
            if set(data)-{'status','city','description','confirmPublication'} or not all(isinstance(data.get(k),str) and '\x00' not in data[k] for k in ('city','description')): raise ValueError('Datos inválidos')
            if not 1<=len(data['city'].strip())<=100 or len(data['description'])>4000: raise ValueError('Datos inválidos')
    if action=='review':
        b=kw['body']
        if set(b)!={'revision','review'} or type(b['revision']) is not int or not 1<=b['revision']<2**63-1 or not isinstance(b['review'],dict): raise ValueError('Revisión inválida')
        data=b['review']
        if data.get('action') not in ('create','link','discard'): raise ValueError('Acción inválida')
    if action=='inquiry':
        b=kw['body']; key=kw.get('key')
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',key): raise ValueError('Idempotency-Key inválida')
        if set(b)!={'name','phone','message','consent'} or b['consent'] is not True: raise ValueError('Autorización explícita requerida')
        if any(not isinstance(b[k],str) or '\x00' in b[k] for k in ('name','phone','message')): raise ValueError('Datos inválidos')
        data={**b,'name':b['name'].strip(),'phone':b['phone'].strip(),'message':b['message'].strip()}
        if not 1<=len(data['name'])<=120 or not re.fullmatch(r'\+?[0-9]{7,15}',data['phone']) or len(data['message'])>2000: raise ValueError('Datos inválidos')
        digest=hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_market_public' if public else 'SET LOCAL ROLE nexo_client_writer')
            th=None if public else accounts.token_hash(token)
            if action=='catalog': query,args='SELECT nexo.public_catalog(NULL,%s,%s,%s)',(after,limit,Jsonb(filters))
            elif action=='detail': query,args="SELECT nexo.public_catalog(%s,'',1,'{}'::jsonb)",(rid,)
            elif action=='inquiry': query,args='SELECT nexo.capture_inquiry(%s,%s,%s,%s)',(rid,key,digest,Jsonb(data))
            elif action=='get': query,args='SELECT nexo.manager_listing(%s,%s)',(th,rid)
            elif action=='save': query,args='SELECT nexo.manage_listing(%s,%s,%s,%s,%s)',(th,rid,b['propertyRevision'],b['revision'],Jsonb(data))
            elif action=='inbox': query,args='SELECT nexo.manager_inquiries(%s,%s,%s)',(th,after,limit)
            elif action=='candidates': query,args='SELECT nexo.inquiry_candidates(%s,%s,%s,%s)',(th,rid,after,limit)
            elif action=='review': query,args='SELECT nexo.review_inquiry(%s,%s,%s,%s)',(th,rid,b['revision'],Jsonb(data))
            else: raise ValueError('Acción inválida')
            return conn.execute(query,args).fetchone()[0]
    except psycopg.Error as exc:
        errors={'NX402':(402,'Cupo de suscripción alcanzado o plan restringido.'),'NX400':(400,'Datos inválidos'),'NX401':(401,'Iniciá sesión para abrir tu panel.'),
                'NX403':(403,'Acceso de gerencia requerido'),'NX404':(404,'Registro no encontrado'),
                'NX409':(409,'El registro cambió o la solicitud no puede completarse.'),'NX429':(429,'Límite de consultas alcanzado.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate];raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
