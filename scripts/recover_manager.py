#!/usr/bin/env python3
"""Offline manager recovery by a trusted operator; no public reset endpoint."""
import argparse
import getpass
import os
import re
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import accounts

def recover_manager(dsn,workspace,uid,password,reference):
    import psycopg
    if not all(isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',x) for x in (workspace,uid,reference)):
        raise ValueError('Identificadores inválidos.')
    digest,salt=accounts.password_values(password)
    with psycopg.connect(dsn) as conn:
        from scripts.postgres_backup import owner_required
        owner_required(conn)
        row=conn.execute("""SELECT u.id FROM nexo.users u JOIN nexo.workspaces w ON w.id=u.workspace_id
          WHERE u.id=%s AND u.workspace_id=%s AND u.role='admin' AND u.workspace_kind='agency'
          AND u.active=1 AND w.kind='agency' AND w.active=1 FOR UPDATE OF u FOR SHARE OF w""",(uid,workspace)).fetchone()
        if row is None: raise ValueError('Gerencia activa no encontrada.')
        conn.execute('UPDATE nexo.users SET password_hash=%s,salt=%s WHERE id=%s',(digest,salt,uid))
        revoked=conn.execute('DELETE FROM nexo.sessions WHERE user_id=%s',(uid,)).rowcount
        # Clear only the target login-name and self-security throttle, not global limits.
        conn.execute("""DELETE FROM nexo.login_attempts WHERE attempt_key IN
          (SELECT 'v2-manager:name:'||encode(sha256(convert_to(username,'UTF8')),'hex') FROM nexo.users WHERE id=%s
          UNION ALL SELECT 'v2-security:uid:'||encode(sha256(convert_to(%s,'UTF8')),'hex'))""",(uid,uid))
        conn.execute("""INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
          VALUES('operator_manager_recovery_v2',%s,to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),%s,NULL)""",(uid,workspace))
        conn.execute("""INSERT INTO nexo.audit(action,record_id,created,workspace_id,actor_id)
          VALUES('operator_recovery_ticket_v2',%s,to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),%s,NULL)""",(reference,workspace))
        return revoked

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace')
    parser.add_argument('manager')
    parser.add_argument('ticket')
    args=parser.parse_args()
    dsn=os.environ.get('NEXO_MAINTENANCE_DSN')
    if not dsn or not sys.stdin.isatty(): raise SystemExit('Terminal interactiva y credencial de mantenimiento requeridas.')
    print('Verificá identidad, autorización y ticket antes de recuperar la cuenta.')
    if input('Escribí RECUPERAR para confirmar: ')!='RECUPERAR': raise SystemExit('Cancelado.')
    pw=getpass.getpass('Nueva contraseña: ')
    if pw!=getpass.getpass('Repetir contraseña: '): raise SystemExit('Contraseñas distintas.')
    try:
        revoked=recover_manager(dsn,args.workspace,args.manager,pw,args.ticket)
        print('Contraseña restablecida; sesiones revocadas:',revoked)
    except Exception:
        raise SystemExit('Recuperación no completada; revisá identidad, permisos y configuración.') from None

if __name__=='__main__': main()
