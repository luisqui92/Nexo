"""Restricted provider-queue primitives. No transport or external calls."""
def claim_provider(conn):
    if not conn.autocommit:
        raise ValueError('Worker requires autocommit')
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute('SET LOCAL ROLE nexo_provider_worker')
        row=conn.execute('SELECT * FROM nexo.claim_provider_analysis()').fetchone()
        return dict(zip(('id','lease','transcript','provider','model','inputLimit','outputLimit','reservedMicroUSD'),row)) if row else None


def finish_provider(conn,job,*,result=None,input_tokens=None,output_tokens=None,error=False):
    from psycopg.types.json import Jsonb
    if not conn.autocommit:
        raise ValueError('Worker requires autocommit')
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute('SET LOCAL ROLE nexo_provider_worker')
        return conn.execute('SELECT nexo.finish_provider_analysis(%s,%s,%s,%s,%s,%s)',
            (job['id'],job['lease'],Jsonb(result) if result is not None else None,input_tokens,output_tokens,error)).fetchone()[0]
