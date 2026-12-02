"""Opt-in laboratory primitives. Never contact a provider or report real billing."""
from .worker_runner import local_processor


def reserve(conn,job):
    if not conn.autocommit:
        raise ValueError('Worker requires autocommit')
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute('SET LOCAL ROLE nexo_ai_worker')
        row=conn.execute('SELECT * FROM nexo.reserve_simulated_call(%s,%s)',(job['id'],job['lease'])).fetchone()
        return dict(zip(('inputLimit','outputLimit','reservedMicroUSD'),row)) if row else None


def simulate(transcript,limits):
    """Count UTF-8 bytes as artificial units, not real model tokens."""
    result=local_processor(transcript)
    input_units=len(transcript.encode('utf-8'))
    output_units=len(result['summary'].encode('utf-8'))
    if input_units>limits['inputLimit'] or output_units>limits['outputLimit']:
        raise ValueError('Simulated capacity exceeded')
    return result,input_units,output_units


def settle(conn,job,input_units,output_units):
    if not conn.autocommit:
        raise ValueError('Worker requires autocommit')
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        conn.execute('SET LOCAL ROLE nexo_ai_worker')
        return conn.execute('SELECT nexo.settle_simulated_call(%s,%s,%s,%s)',
            (job['id'],job['lease'],input_units,output_units)).fetchone()[0]
