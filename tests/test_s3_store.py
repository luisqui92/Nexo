"""AWS SDK Stubber only: no network, no AWS account required."""
import base64
import hashlib
import importlib.util
import io
import unittest
from nexo_api.s3_store import S3ObjectStore
from nexo_api.object_store import IntegrityError

KEY='private/'+'a'*64+'/12345678-1234-1234-1234-123456789abc'
DATA=b'private file'
HASH=hashlib.sha256(DATA).hexdigest()
CHECKSUM=base64.b64encode(bytes.fromhex(HASH)).decode()
TARGET={'Bucket':'nexo-fixture-private','Key':KEY,'ExpectedBucketOwner':'123456789012'}


@unittest.skipUnless(importlib.util.find_spec('boto3'),'Requires storage SDK')
class S3Store(unittest.TestCase):
    def setUp(self):
        import boto3
        from botocore.stub import Stubber,ANY
        client=boto3.client('s3',region_name='us-east-2',aws_access_key_id='fixture',
                            aws_secret_access_key='fixture-not-real')
        self.store=S3ObjectStore(client,TARGET['Bucket'],TARGET['ExpectedBucketOwner'])
        self.stub=Stubber(client)
        self.stub.activate()
        self.addCleanup(self.stub.deactivate)
        self.put={**TARGET,'Body':ANY,'ContentLength':len(DATA),'ContentType':'application/octet-stream',
                  'ChecksumSHA256':CHECKSUM,'IfNoneMatch':'*','ServerSideEncryption':'AES256'}
        self.head={**TARGET,'ChecksumMode':'ENABLED'}
        self.valid={'ContentLength':len(DATA),'ChecksumSHA256':CHECKSUM,
                    'ChecksumType':'FULL_OBJECT','ServerSideEncryption':'AES256'}

    def upload(self):
        return self.store.put_verified(KEY,io.BytesIO(DATA),len(DATA),HASH)

    def test_success(self):
        self.stub.add_response('put_object',{},self.put)
        self.stub.add_response('head_object',self.valid,self.head)
        self.assertEqual(self.upload(),(len(DATA),HASH))
        self.stub.assert_no_pending_responses()

    def test_replay_and_mismatch(self):
        for checksum in (CHECKSUM,'wrong'):
            self.stub.add_client_error('put_object','PreconditionFailed',http_status_code=412,expected_params=self.put)
            self.stub.add_response('head_object',{**self.valid,'ChecksumSHA256':checksum},self.head)
            if checksum==CHECKSUM:
                self.assertEqual(self.upload(),(len(DATA),HASH))
            else:
                with self.assertRaises(IntegrityError):
                    self.upload()
        self.stub.assert_no_pending_responses()

    def test_fail_closed(self):
        for code,status in [('AccessDenied',403),('ConditionalRequestConflict',409),('InternalError',500)]:
            self.stub.add_client_error('put_object',code,http_status_code=status,expected_params=self.put)
            with self.assertRaises(OSError):
                self.upload()
        self.stub.add_response('put_object',{},self.put)
        self.stub.add_response('head_object',{'ContentLength':len(DATA)},self.head)
        with self.assertRaises(IntegrityError):
            self.upload()
        self.stub.assert_no_pending_responses()

    def test_bad_content_no_s3_call(self):
        with self.assertRaises(IntegrityError):
            self.store.put_verified(KEY,io.BytesIO(b'wrong'),len(DATA),HASH)
        with self.assertRaises(ValueError):
            self.store.put_verified('../outside',io.BytesIO(DATA),len(DATA),HASH)
        self.stub.assert_no_pending_responses()

    def test_download_integrity(self):
        from botocore.response import StreamingBody
        for body,ok in [(DATA,True),(b'x'*len(DATA),False)]:
            response={**self.valid,'Body':StreamingBody(io.BytesIO(body),len(body))}
            self.stub.add_response('get_object',response,self.head)
            output=io.BytesIO()
            if ok:
                self.assertEqual(self.store.read_verified(KEY,output,len(DATA),HASH),(len(DATA),HASH))
                self.assertEqual(output.getvalue(),DATA)
            else:
                with self.assertRaises(IntegrityError):
                    self.store.read_verified(KEY,output,len(DATA),HASH)
        self.stub.assert_no_pending_responses()

    def test_download_missing_checksum(self):
        from botocore.response import StreamingBody
        raw=io.BytesIO(DATA)
        self.stub.add_response('get_object',{'ContentLength':len(DATA),'Body':StreamingBody(raw,len(DATA))},self.head)
        with self.assertRaises(IntegrityError):
            self.store.read_verified(KEY,io.BytesIO(),len(DATA),HASH)
        self.assertTrue(raw.closed)
        self.stub.assert_no_pending_responses()
