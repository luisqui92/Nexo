"""Single-job opt-in commercial runner. No automatic retry or live deployment."""
import asyncio
import os
import re
from .provider_worker import claim_provider,finish_provider
from .openai_provider import analyze,ProviderFailure


def run_once(conn,*,api_key,model,analyzer=analyze):
    # Validate credentials before taking a job (a claim irreversibly reserves money).
    if (not isinstance(api_key,str) or not 16<=len(api_key)<=512 or any(c.isspace() for c in api_key)
        or not isinstance(model,str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',model)):
        raise ValueError('Invalid provider configuration')
    job=claim_provider(conn)
    if job is None:
        return 'idle'
    try:
        sheet,usage=asyncio.run(analyzer(job,api_key=api_key,allowed_model=model))
    except ProviderFailure as exc:
        i,o=exc.usage if exc.usage is not None else (None,None)
        return 'failed' if finish_provider(conn,job,input_tokens=i,output_tokens=o,error=True) else 'discarded'
    # Unknown DB commit outcome must not repeat the provider call.
    return 'succeeded' if finish_provider(conn,job,result=sheet,input_tokens=usage[0],output_tokens=usage[1]) else 'discarded'


def main():
    # Explicit one-shot lab gate; nothing launches this from the API or local worker.
    if os.environ.get('NEXO_LAB_PROVIDER_ENABLE')!='1' or os.environ.get('NEXO_DEPLOYMENT')=='1':
        raise SystemExit('Proveedor deshabilitado; solo laboratorio autorizado.')
    dsn=os.environ.get('NEXO_LAB_PROVIDER_DSN')
    key=os.environ.get('NEXO_LAB_OPENAI_API_KEY')
    model=os.environ.get('NEXO_LAB_OPENAI_MODEL')
    if not dsn or not key or not model:
        raise SystemExit('Falta configuración dedicada del proveedor.')
    try:
        import psycopg
        with psycopg.connect(dsn,autocommit=True,connect_timeout=5,application_name='nexo-provider-once') as conn:
            outcome=run_once(conn,api_key=key,model=model)
        print('Provider cycle:',outcome)
        return 0 if outcome in ('idle','succeeded','discarded') else 1
    except Exception:
        # Do not print exception details; may contain credentials or source data.
        raise SystemExit('Ciclo interrumpido; revisar estado persistente sin reenviar.') from None


if __name__=='__main__':
    raise SystemExit(main())
