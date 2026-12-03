"""Mock HTTP only. No external requests or real API credentials."""
import importlib.util
import json
import unittest
from unittest.mock import Mock,patch
import asyncio
from nexo_api.openai_provider import analyze,ProviderFailure,FIELDS,LISTS
from nexo_api import provider_runner

MODEL='fixture-model'
KEY='fixture-key-not-real'
JOB={'id':'j','lease':'l','provider':'openai','model':MODEL,'transcript':'Cliente solicita una casa con jardín.',
     'inputLimit':1000,'outputLimit':1000,'reservedMicroUSD':2000}
SHEET={k:[] if k in LISTS else None for k in FIELDS}
SHEET['summary']='Casa con jardín'


@unittest.skipUnless(importlib.util.find_spec('httpx'),'Requires API dependencies')
class OpenAIAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_count_and_generate(self):
        import httpx
        calls=[]
        def handler(request):
            calls.append((request.url.path,json.loads(request.content)))
            self.assertEqual(request.url.host,'api.openai.com')
            self.assertEqual(request.headers['Authorization'],'Bearer '+KEY)
            if request.url.path.endswith('/input_tokens'):
                return httpx.Response(200,json={'object':'response.input_tokens','input_tokens':100})
            return httpx.Response(200,json=self.response())
        result,usage=await analyze(JOB,api_key=KEY,allowed_model=MODEL,transport=httpx.MockTransport(handler))
        self.assertEqual((result,usage),(SHEET,(100,20)))
        self.assertEqual(len(calls),2)
        count,create=calls[0][1],calls[1][1]
        self.assertEqual(count,{k:v for k,v in create.items() if k not in ('max_output_tokens','store','background')})
        self.assertFalse(create['store'])
        self.assertFalse(create['background'])
        self.assertEqual(create['max_output_tokens'],1000)

    @staticmethod
    def response():
        return {'model':MODEL,'status':'completed','usage':{'input_tokens':100,'output_tokens':20},
                'output':[{'type':'message','role':'assistant','status':'completed',
                           'content':[{'type':'output_text','text':json.dumps(SHEET)}]}]}

    async def test_over_limit_no_generation(self):
        import httpx
        handler=Mock(return_value=httpx.Response(200,json={'object':'response.input_tokens','input_tokens':1001}))
        with self.assertRaises(ProviderFailure):
            await analyze(JOB,api_key=KEY,allowed_model=MODEL,transport=httpx.MockTransport(handler))
        self.assertEqual(handler.call_count,1)

    async def test_failure_no_retry(self):
        import httpx
        cases=[
            ({**self.response(),'status':'incomplete'},(100,20)),
            ({**self.response(),'model':'other'},(100,20)),
            ({**self.response(),'usage':{'input_tokens':100,'output_tokens':1001}},None),
            ({**self.response(),'output':[]},(100,20)),
        ]
        for response,usage in cases:
            handler=Mock(side_effect=[httpx.Response(200,json={'object':'response.input_tokens','input_tokens':100}),
                                      httpx.Response(200,json=response)])
            with self.assertRaises(ProviderFailure) as err:
                await analyze(JOB,api_key=KEY,allowed_model=MODEL,transport=httpx.MockTransport(handler))
            self.assertEqual(err.exception.usage,usage)
            self.assertEqual(handler.call_count,2)
        handler=Mock(return_value=httpx.Response(429,json={'error':'private'}))
        with self.assertRaises(ProviderFailure):
            await analyze(JOB,api_key=KEY,allowed_model=MODEL,transport=httpx.MockTransport(handler))
        self.assertEqual(handler.call_count,1)

    async def test_deadline_and_config(self):
        import httpx
        async def slow(request):
            await asyncio.sleep(1)
            return httpx.Response(200,json={})
        with self.assertRaises(ProviderFailure):
            await analyze(JOB,api_key=KEY,allowed_model=MODEL,transport=httpx.MockTransport(slow),deadline=.01)
        handler=Mock()
        with self.assertRaises(ProviderFailure):
            await analyze(JOB,api_key=KEY,allowed_model='different',transport=httpx.MockTransport(handler))
        handler.assert_not_called()


class ProviderRunner(unittest.TestCase):
    def test_success_and_uncertain_outcome(self):
        conn=Mock()
        async def good(*args,**kwargs):
            return SHEET,(100,20)
        async def failure(*args,**kwargs):
            raise ProviderFailure('invalid',(100,20))
        with patch.object(provider_runner,'claim_provider',return_value=JOB),patch.object(provider_runner,'finish_provider',return_value=True) as finish:
            self.assertEqual(provider_runner.run_once(conn,api_key=KEY,model=MODEL,analyzer=good),'succeeded')
            finish.assert_called_once_with(conn,JOB,result=SHEET,input_tokens=100,output_tokens=20)
            finish.reset_mock()
            self.assertEqual(provider_runner.run_once(conn,api_key=KEY,model=MODEL,analyzer=failure),'failed')
            finish.assert_called_once_with(conn,JOB,input_tokens=100,output_tokens=20,error=True)

    def test_disabled_by_default(self):
        with patch.dict('os.environ',{},clear=True):
            with self.assertRaises(SystemExit):
                provider_runner.main()
