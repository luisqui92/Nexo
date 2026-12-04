"""Manual social capture and fresh fact-based drafts. No platform login or send."""
import re
from .agent_auth import query,token_digest

def capture(pool,headers,body):
    from psycopg.types.json import Jsonb
    if not isinstance(body,dict) or not {'channel','externalKey','kind','message'}<=set(body) or set(body)-{'channel','externalKey','kind','message','propertyId'}:
        raise ValueError('Datos inválidos')
    if body['channel'] not in ('facebook','instagram','tiktok','whatsapp') or body['kind'] not in ('comment','message'):
        raise ValueError('Canal inválido')
    for key,limit in [('externalKey',180),('message',4000)]:
        val=body[key]
        if not isinstance(val,str) or not 1<=len(val.strip())<=limit or '\x00' in val: raise ValueError('Texto inválido')
    prop=body.get('propertyId')
    if prop is not None and (not isinstance(prop,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',prop)):
        raise ValueError('Inmueble inválido')
    return query(pool,'SELECT nexo.social_capture(%s,%s)',(token_digest(headers),Jsonb(body)))[0]

def page(pool,headers,after,limit,status):
    if not isinstance(after,str) or (after and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',after)) or type(limit) is not int or not 1<=limit<=100 or status not in ('pending','handled'):
        raise ValueError('Página inválida')
    return query(pool,'SELECT nexo.social_page(%s,%s,%s,%s)',(token_digest(headers),after,limit,status))[0]

def handle(pool,headers,rid,body):
    if body!={'confirmHandled':True} or type(body.get('confirmHandled')) is not bool or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',rid):
        raise ValueError('Confirmación requerida')
    return query(pool,'SELECT nexo.social_handle(%s,%s)',(token_digest(headers),rid))[0]
