"""Queue primitives for trusted workers with a separate restricted DB login."""
def claim(conn):
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute('SET LOCAL ROLE nexo_ai_worker')
        row=conn.execute('SELECT * FROM nexo.claim_analysis()').fetchone()
        return dict(zip(('id','lease','transcript','attempt'),row)) if row else None


def finish(conn,job,*,result=None,error=None):
    from psycopg.types.json import Jsonb
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute('SET LOCAL ROLE nexo_ai_worker')
        return conn.execute('SELECT nexo.finish_analysis(%s,%s,%s,%s)',
            (job['id'],job['lease'],Jsonb(result) if result is not None else None,error)).fetchone()[0]
