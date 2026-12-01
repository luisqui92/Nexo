"""Regression tests for the first concurrency boundary."""
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import server
import test_flows as flows
from test_flows import request


class ScalabilityTests(unittest.TestCase):
    def setUp(self):
        # Reuse the established isolated HTTP fixture without inheriting its tests.
        flows.VisitFlow.setUp(self)

    def test_slow_analysis_does_not_block_crm(self):
        entered = threading.Event()
        release = threading.Event()

        def upstream(text):
            entered.set()
            if not release.wait(10):
                raise RuntimeError('test timed out')
            return {'sheet': {}, 'method': 'ai', 'source': 'text'}

        with patch('server.analyse', side_effect=upstream):
            with ThreadPoolExecutor(max_workers=2) as pool:
                slow = pool.submit(request, 'POST', '/api/analyse', {'text': 'Una conversación de prueba suficientemente larga.'})
                try:
                    self.assertTrue(entered.wait(3))
                    fast = pool.submit(request, 'GET', '/api/state')
                    self.assertEqual(fast.result(timeout=3)['status'], 200)
                finally:
                    release.set()
                self.assertEqual(slow.result(timeout=3)['status'], 200)

    def test_revoked_session_does_not_receive_analysis(self):
        entered = threading.Event()
        release = threading.Event()

        def upstream(text):
            entered.set()
            if not release.wait(10):
                raise RuntimeError('test timed out')
            return {'sheet': {}, 'method': 'ai'}

        with patch('server.analyse', side_effect=upstream):
            with ThreadPoolExecutor(max_workers=2) as pool:
                slow = pool.submit(request, 'POST', '/api/analyse', {'text': 'Una conversación de prueba suficientemente larga.'})
                try:
                    self.assertTrue(entered.wait(3))
                    logout = pool.submit(request, 'POST', '/api/auth/logout')
                    self.assertEqual(logout.result(timeout=3)['status'], 200)
                finally:
                    release.set()
                self.assertEqual(slow.result(timeout=3)['status'], 401)
