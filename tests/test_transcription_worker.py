"""No paid requests: exercise the fixed transcription transport."""
import importlib.util
import io
import unittest
from nexo_api.transcription_worker import transcribe,TranscriptionFailure

@unittest.skipUnless(importlib.util.find_spec('httpx'),'Requires HTTP client')
class TranscriptionTransport(unittest.IsolatedAsyncioTestCase):
    async def test_single_request_and_failure(self):
        import httpx
        job={'model':'gpt-4o-mini-transcribe','mime':'audio/mp4','size':4}
        calls=[]
        def success(request):
            calls.append(request)
            self.assertEqual(str(request.url),'https://api.openai.com/v1/audio/transcriptions')
            self.assertEqual(request.headers['authorization'],'Bearer fixture-provider-key')
            self.assertIn(b'gpt-4o-mini-transcribe',request.read())
            return httpx.Response(200,json={'text':' Texto comercial '})
        result=await transcribe(job,io.BytesIO(b'data'),api_key='fixture-provider-key',transport=httpx.MockTransport(success))
        self.assertEqual(result,'Texto comercial')
        self.assertEqual(len(calls),1)
        for status,expected in [(429,'provider_rejected'),(503,'outcome_unknown'),(302,'outcome_unknown')]:
            count=[]
            def fail(request):
                count.append(request)
                return httpx.Response(status)
            with self.assertRaisesRegex(TranscriptionFailure,expected):
                await transcribe(job,io.BytesIO(b'data'),api_key='fixture-provider-key',transport=httpx.MockTransport(fail))
            self.assertEqual(len(count),1)
