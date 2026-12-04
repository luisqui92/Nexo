"""One-shot transcription worker. A claimed audio is never automatically replayed."""
import asyncio
import json
import os
import tempfile

MODEL='gpt-4o-mini-transcribe'
MAX_AUDIO=25000000
MAX_RESPONSE=2*1024*1024
MIME_EXT={'audio/mp4':'.m4a','audio/m4a':'.m4a','audio/x-m4a':'.m4a',
          'audio/webm':'.webm','audio/mpeg':'.mp3','audio/mp3':'.mp3','audio/wav':'.wav','audio/x-wav':'.wav'}

class TranscriptionFailure(Exception):
    pass

def valid_key(key):
    return isinstance(key,str) and 16<=len(key)<=512 and not any(c.isspace() for c in key)

def query(conn,sql,args=()):
    if not conn.autocommit: raise ValueError('Worker requires autocommit')
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute('SET LOCAL ROLE nexo_provider_worker')
        return conn.execute(sql,args).fetchone()

def claim(conn):
    row=query(conn,'SELECT * FROM nexo.claim_transcription()')
    return dict(zip(('id','lease','key','size','sha256','mime','filename','model'),row)) if row else None

def finish(conn,job,*,text=None,error=None):
    return query(conn,'SELECT nexo.finish_transcription(%s,%s,%s,%s)',(job['id'],job['lease'],text,error))[0]

async def transcribe(job,source,*,api_key,transport=None,deadline=120):
    import httpx
    if (not valid_key(api_key) or job.get('model')!=MODEL or job.get('mime') not in MIME_EXT
        or type(job.get('size')) is not int or not 1<=job['size']<=MAX_AUDIO or not 0<deadline<=120):
        raise TranscriptionFailure('preparation_failed')
    try:
        async with asyncio.timeout(deadline):
            async with httpx.AsyncClient(transport=transport,trust_env=False,follow_redirects=False,
                timeout=httpx.Timeout(60,connect=5)) as client:
                async with client.stream('POST','https://api.openai.com/v1/audio/transcriptions',
                    headers={'Authorization':'Bearer '+api_key,'Accept':'application/json','Accept-Encoding':'identity'},
                    data={'model':MODEL,'language':'es','response_format':'json'},
                    files={'file':('grabacion'+MIME_EXT[job['mime']],source,job['mime'])}) as response:
                    if response.status_code in (400,401,403,404,413,415,422,429):
                        raise TranscriptionFailure('provider_rejected')
                    if response.status_code!=200:
                        raise TranscriptionFailure('outcome_unknown')
                    raw=bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw)+len(chunk)>MAX_RESPONSE: raise TranscriptionFailure('outcome_unknown')
                        raw.extend(chunk)
        payload=json.loads(raw)
        text=payload.get('text') if isinstance(payload,dict) else None
        if not isinstance(text,str) or not 1<=len(text.strip())<=150000 or '\x00' in text:
            raise TranscriptionFailure('outcome_unknown')
        return text.strip()
    except TranscriptionFailure:
        raise
    except (httpx.HTTPError,TimeoutError,ValueError,UnicodeError):
        raise TranscriptionFailure('outcome_unknown') from None

def run_once(conn,*,store,api_key,transcriber=transcribe):
    if not valid_key(api_key): raise ValueError('Invalid provider configuration')
    job=claim(conn)
    if job is None: return 'idle'
    with tempfile.TemporaryFile() as source:
        try:
            if job['model']!=MODEL or job['mime'] not in MIME_EXT or not 1<=job['size']<=MAX_AUDIO:
                raise ValueError('Invalid audio')
            measured=store.read_verified(job['key'],source,job['size'],job['sha256'])
            if measured!=(job['size'],job['sha256']): raise ValueError('Invalid object integrity')
            source.seek(0)
        except (OSError,ValueError):
            return 'failed' if finish(conn,job,error='preparation_failed') else 'discarded'
        if not query(conn,'SELECT nexo.transcription_dispatch_allowed(%s,%s)',(job['id'],job['lease']))[0]:
            finish(conn,job,error='preparation_failed')
            return 'discarded'
        try:
            text=asyncio.run(transcriber(job,source,api_key=api_key))
        except TranscriptionFailure as exc:
            return 'failed' if finish(conn,job,error=str(exc)) else 'discarded'
        # A failure or lost database commit here never causes another paid call.
        return 'succeeded' if finish(conn,job,text=text) else 'discarded'

def main():
    if os.environ.get('NEXO_LAB_TRANSCRIPTION_ENABLE')!='1' or os.environ.get('NEXO_DEPLOYMENT')=='1':
        raise SystemExit('Transcripción deshabilitada; laboratorio autorizado únicamente.')
    dsn=os.environ.get('NEXO_LAB_PROVIDER_DSN')
    key=os.environ.get('NEXO_LAB_OPENAI_API_KEY')
    if not dsn or not valid_key(key): raise SystemExit('Falta configuración dedicada.')
    try:
        import psycopg
        from .s3_store import build_s3_store
        store=build_s3_store(os.environ.get('NEXO_LAB_S3_BUCKET'),os.environ.get('NEXO_LAB_S3_OWNER'),os.environ.get('NEXO_LAB_S3_REGION'))
        with psycopg.connect(dsn,autocommit=True,connect_timeout=5,application_name='nexo-transcription-once') as conn:
            outcome=run_once(conn,store=store,api_key=key)
        print('Transcription cycle:',outcome)
        return 0 if outcome in ('idle','succeeded','discarded') else 1
    except Exception:
        raise SystemExit('Ciclo interrumpido; revisar estado persistente sin reenviar.') from None

if __name__=='__main__':
    raise SystemExit(main())
