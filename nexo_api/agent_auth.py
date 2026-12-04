"""Opt-in PostgreSQL agent authentication, restricted to the lab runtime."""
import hmac
import re
import secrets
import accounts
from .postgres import DatabaseUnavailable

SESSION_SECONDS=28800

def query(pool,sql,args):
    import psycopg
    from psycopg_pool import PoolTimeout,PoolClosed,TooManyRequests
    try:
        with pool.connection() as conn,conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute('SET LOCAL ROLE nexo_authenticator')
            return conn.execute(sql,args).fetchone()
    except psycopg.Error as exc:
        errors={'NX401':(401,'Iniciá sesión nuevamente.'),'NX402':(402,'Cupo de suscripción alcanzado o plan restringido.'),'NX400':(400,'Datos inválidos'),'NX403':(403,'Acceso de gerencia requerido'),
                'NX404':(404,'Registro no encontrado'),'NX409':(409,'La solicitud entra en conflicto con un registro existente.')}
        if exc.sqlstate in errors:
            status,message=errors[exc.sqlstate]
            raise accounts.AccessError(message,status) from None
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None
    except (PoolTimeout,PoolClosed,TooManyRequests):
        raise DatabaseUnavailable('Datos temporalmente no disponibles') from None

def login(pool,body,*,manager=False):
    if set(body)!={'username','password'} or not isinstance(body['username'],str) or not isinstance(body['password'],str):
        raise ValueError('Datos de acceso inválidos')
    name=body['username'].strip().lower()
    password=body['password']
    if not re.fullmatch(r'[a-z0-9_.@-]{1,60}',name) or not 1<=len(password)<=256:
        raise ValueError('Datos de acceso inválidos')
    prefix='manager' if manager else 'agent'
    allowed,uid,digest,salt=query(pool,f'SELECT * FROM nexo.{prefix}_login_probe(%s)',(name,))
    if not allowed:
        raise accounts.AccessError('Demasiados intentos. Volvé a intentar más tarde.',429)
    good_format=bool(uid and isinstance(digest,str) and re.fullmatch(r'[0-9a-f]{64}',digest)
                     and isinstance(salt,str) and re.fullmatch(r'[0-9a-f]{32}',salt))
    # Perform PBKDF2 even for an unknown/disabled/non-agent account.
    calculated=accounts.password_hash(password,salt if good_format else '00'*16)
    valid=hmac.compare_digest(calculated,digest if good_format else '0'*64)
    if not good_format or not valid:
        raise accounts.AccessError('Usuario o contraseña incorrectos.',401)
    token=secrets.token_urlsafe(32)
    profile=query(pool,f'SELECT nexo.{prefix}_issue_session(%s,%s,%s,%s)',
                  (uid,digest,salt,accounts.token_hash(token)))[0]
    if profile is None:
        raise accounts.AccessError('Usuario o contraseña incorrectos.',401)
    return profile,token

def token_digest(headers):
    token=accounts.token_from(headers)
    if not token or len(token)>256:
        raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    return accounts.token_hash(token)

def profile(pool,headers,*,manager=False):
    prefix='manager' if manager else 'agent'
    user=query(pool,f'SELECT nexo.{prefix}_session_profile(%s)',(token_digest(headers),))[0]
    if user is None: raise accounts.AccessError('Iniciá sesión para abrir tu panel.',401)
    return user

def logout(pool,headers,*,manager=False):
    prefix='manager' if manager else 'agent'
    query(pool,f'SELECT nexo.{prefix}_revoke_session(%s)',(token_digest(headers),))
    return {'ok':True}

def cookie(token):
    return f'{accounts.COOKIE}={token}; Path=/api/v2; HttpOnly; SameSite=Strict; Secure; Max-Age={SESSION_SECONDS if token else 0}'

def account_security(pool,headers,body,*,manager=False,change=False):
    expected={'currentPassword','newPassword'} if change else {'currentPassword'}
    if not isinstance(body,dict) or set(body)!=expected:
        raise ValueError('Datos inválidos')
    current=body['currentPassword']
    if not isinstance(current,str) or not 1<=len(current)<=256:
        raise ValueError('Contraseña inválida')
    if change:
        new=body['newPassword']
        if not isinstance(new,str) or not 10<=len(new)<=256 or new==current:
            raise ValueError('La contraseña nueva debe ser distinta y tener al menos 10 caracteres')
    role='admin' if manager else 'advisor'
    token=token_digest(headers)
    allowed,uid,digest,salt=query(pool,'SELECT * FROM nexo.account_security_probe(%s,%s)',(token,role))
    if not allowed:
        raise accounts.AccessError('Demasiados intentos. Volvé a intentar más tarde.',429)
    valid_format=bool(isinstance(digest,str) and re.fullmatch(r'[0-9a-f]{64}',digest)
                      and isinstance(salt,str) and re.fullmatch(r'[0-9a-f]{32}',salt))
    calculated=accounts.password_hash(current,salt if valid_format else '00'*16)
    if not valid_format or not hmac.compare_digest(calculated,digest):
        raise accounts.AccessError('Contraseña actual incorrecta.',401)
    new_digest,new_salt=accounts.password_values(new) if change else (None,None)
    return query(pool,'SELECT nexo.account_security_commit(%s,%s,%s,%s,%s,%s,%s)',
                 (token,role,uid,digest,salt,new_digest,new_salt))[0]
