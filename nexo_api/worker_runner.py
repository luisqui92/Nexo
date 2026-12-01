"""Independent local-only analysis worker. No external providers or network I/O
other than the dedicated PostgreSQL connection.
"""
import argparse
import logging
import os
import signal
from threading import Event

from .analysis_worker import claim, finish

LOG = logging.getLogger('nexo.worker')


def local_processor(transcript):
    """A deliberately labelled, deterministic excerpt, not an AI analysis."""
    if not isinstance(transcript, str) or not 15 <= len(transcript.strip()) <= 10000:
        raise ValueError('Invalid source')
    text = ' '.join(transcript.split())
    return {'summary': 'Prueba local (sin análisis IA): ' + text[:1800]}


def run_one(conn, processor=local_processor):
    """Process at most one claim, with no DB transaction during processing."""
    if not conn.autocommit:
        raise ValueError('Worker requires autocommit')
    job = claim(conn)
    if job is None:
        return 'idle'
    try:
        result = processor(job['transcript'])
    except ValueError:
        LOG.warning('Invalid local input')
        accepted = finish(conn, job, error='permanent')
        return 'failed' if accepted else 'discarded'
    except Exception:
        # Never log a transcript, lease, DSN or exception details.
        LOG.warning('Local processing failed')
        accepted = finish(conn, job, error='temporary')
        return 'retry' if accepted else 'discarded'
    accepted = finish(conn, job, result=result)
    return 'succeeded' if accepted else 'discarded'


def run_worker(connect, stop, *, database_errors, processor=local_processor,
               poll=1.0, once=False):
    """Reconnect on database errors. An ambiguous finish is not replayed:
    the persisted state and lease recovery determine what happens next.
    """
    if not 0.1 <= poll <= 30:
        raise ValueError('Poll interval outside bounds')
    delay = 1.0
    while not stop.is_set():
        try:
            with connect() as conn:
                while not stop.is_set():
                    outcome = run_one(conn, processor)
                    delay = 1.0
                    LOG.debug('Worker cycle: %s', outcome)
                    if once:
                        return 0 if outcome in ('succeeded', 'idle', 'discarded') else 1
                    if outcome == 'idle':
                        stop.wait(poll)
        except database_errors:
            LOG.warning('Database unavailable; worker will reconnect')
            if once:
                return 2
            stop.wait(delay)
            delay = min(delay * 2, 30.0)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='Nexo local laboratory worker')
    parser.add_argument('--once', action='store_true', help='Process at most one job')
    parser.add_argument('--poll', type=float, default=1.0)
    args = parser.parse_args(argv)
    if not 0.1 <= args.poll <= 30:
        parser.error('--poll must be between 0.1 and 30 seconds')
    dsn = os.environ.get('NEXO_LAB_WORKER_DSN')
    if not dsn or os.environ.get('NEXO_DEPLOYMENT') == '1':
        parser.error('Set NEXO_LAB_WORKER_DSN for the private laboratory only')
    try:
        import psycopg
    except ImportError:
        parser.error('Install requirements-postgres-migration.txt')
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    stop = Event()

    def request_stop(signum, frame):
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    LOG.info('Local test worker started; no external AI provider')
    code = run_worker(
        lambda: psycopg.connect(dsn, autocommit=True, connect_timeout=5,
                                application_name='nexo-local-worker'),
        stop, database_errors=(psycopg.Error,), poll=args.poll, once=args.once)
    LOG.info('Local test worker stopped')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
