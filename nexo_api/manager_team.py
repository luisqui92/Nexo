"""Narrow agency manager operations. Never accept tenant or role from HTTP."""
import re
import accounts
from .agent_auth import query,token_digest,profile

def list_team(pool,headers,after,limit):
    if not isinstance(after,str) or (after and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',after)) or type(limit) is not int or not 1<=limit<=100:
        raise ValueError('Página inválida')
    return query(pool,'SELECT nexo.manager_team(%s,%s,%s)',(token_digest(headers),after,limit))[0]

def add_advisor(pool,headers,body):
    profile(pool,headers,manager=True)
    if set(body)!={'username','name','password'} or not isinstance(body['username'],str) or not isinstance(body['name'],str):
        raise ValueError('Datos inválidos')
    username=body['username'].strip().lower(); name=body['name'].strip()
    if not re.fullmatch(r'[a-z0-9_.@-]{1,60}',username) or not 1<=len(name)<=120 or any(ord(c)<32 or ord(c)==127 for c in name):
        raise ValueError('Datos inválidos')
    digest,salt=accounts.password_values(body['password'])
    return query(pool,'SELECT nexo.manager_add_advisor(%s,%s,%s,%s,%s)',(token_digest(headers),username,name,digest,salt))[0]

def change_advisor(pool,headers,rid,body,*,reset=False):
    profile(pool,headers,manager=True)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',rid):
        raise ValueError('Registro inválido')
    if reset:
        if set(body)!={'password'}: raise ValueError('Datos inválidos')
        digest,salt=accounts.password_values(body['password'])
        active=None
    else:
        if set(body)!={'active'} or type(body['active']) is not bool: raise ValueError('Datos inválidos')
        active=body['active'];digest=salt=None
    return query(pool,'SELECT nexo.manager_advisor_change(%s,%s,%s,%s,%s)',(token_digest(headers),rid,active,digest,salt))[0]
