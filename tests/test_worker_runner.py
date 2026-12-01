"""Worker lifecycle and privacy tests without external dependencies."""
from contextlib import contextmanager
from threading import Event
import unittest
from unittest.mock import Mock, patch

from nexo_api import worker_runner as runner


class WorkerRunner(unittest.TestCase):
    def test_local_processor(self):
        source = 'Cliente solicita una casa con jardín.'
        result = runner.local_processor(source)
        self.assertEqual(result, runner.local_processor(source))
        self.assertTrue(result['summary'].startswith('Prueba local (sin análisis IA): '))
        self.assertIn(source, result['summary'])
        self.assertLessEqual(len(runner.local_processor('a'*10000)['summary']), 2000)
        with self.assertRaises(ValueError):
            runner.local_processor('corto')

    def test_run_one_outcomes(self):
        conn = Mock(autocommit=True)
        job = {'id':'j','lease':'l','transcript':'Texto de prueba largo'}
        with patch.object(runner,'claim',return_value=None),patch.object(runner,'finish') as finish:
            self.assertEqual(runner.run_one(conn),'idle')
            finish.assert_not_called()
        with patch.object(runner,'claim',return_value=job),patch.object(runner,'finish',return_value=True) as finish:
            self.assertEqual(runner.run_one(conn),'succeeded')
            finish.assert_called_once_with(conn,job,result=runner.local_processor(job['transcript']))
        with patch.object(runner,'claim',return_value=job),patch.object(runner,'finish',return_value=False):
            self.assertEqual(runner.run_one(conn),'discarded')
        with patch.object(runner,'claim',return_value=job),patch.object(runner,'finish',return_value=True) as finish:
            with self.assertLogs('nexo.worker',level='WARNING') as logs:
                self.assertEqual(runner.run_one(conn,Mock(side_effect=RuntimeError('secret transcript'))),'retry')
            self.assertNotIn('secret transcript',' '.join(logs.output))
            finish.assert_called_once_with(conn,job,error='temporary')
        with patch.object(runner,'claim',return_value=job),patch.object(runner,'finish',return_value=True) as finish:
            self.assertEqual(runner.run_one(conn,Mock(side_effect=ValueError('invalid'))),'failed')
            finish.assert_called_once_with(conn,job,error='permanent')
        with self.assertRaises(ValueError):
            runner.run_one(Mock(autocommit=False))

    def test_reconnect_and_graceful_stop(self):
        class DBError(Exception):
            pass
        stop=Event()
        waits=[]
        stop.wait=lambda delay: waits.append(delay)
        connection=Mock(autocommit=True)
        closed=[]
        @contextmanager
        def connected():
            try:
                yield connection
            finally:
                closed.append(True)
        connect=Mock(side_effect=[DBError('private dsn'),DBError('private dsn'),connected()])
        def cycle(conn,processor):
            stop.set()
            return 'succeeded'
        with patch.object(runner,'run_one',side_effect=cycle):
            with self.assertLogs('nexo.worker',level='WARNING') as logs:
                self.assertEqual(runner.run_worker(connect,stop,database_errors=(DBError,)),0)
            self.assertNotIn('private dsn',' '.join(logs.output))
        self.assertEqual(waits,[1.0,2.0])
        self.assertEqual(closed,[True])
        self.assertEqual(connect.call_count,3)

    def test_once_and_preexisting_shutdown(self):
        class DBError(Exception):
            pass
        stop=Event()
        @contextmanager
        def connected():
            yield Mock(autocommit=True)
        for outcome,code in [('idle',0),('succeeded',0),('discarded',0),('retry',1),('failed',1)]:
            with patch.object(runner,'run_one',return_value=outcome) as run:
                self.assertEqual(runner.run_worker(connected,stop,database_errors=(DBError,),once=True),code)
                run.assert_called_once()
        self.assertEqual(runner.run_worker(Mock(side_effect=DBError()),stop,database_errors=(DBError,),once=True),2)
        stop.set()
        connect=Mock()
        self.assertEqual(runner.run_worker(connect,stop,database_errors=(DBError,)),0)
        connect.assert_not_called()
