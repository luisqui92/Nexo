"""Private S3 laboratory adapter. No resource creation or public URLs.

A single general-purpose bucket must be fixed for the lifetime of a lab DB.
The bucket policy must enforce conditional writes and deny runtime deletion.
"""
import base64
import re
import tempfile
from .object_store import KEY,MAX_BYTES,LocalObjectStore,IntegrityError


class S3ObjectStore:
    def __init__(self,client,bucket,owner):
        if (not isinstance(bucket,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,61}[a-z0-9]',bucket)
            or bucket.endswith('--x-s3') or not isinstance(owner,str) or not re.fullmatch(r'[0-9]{12}',owner)):
            raise ValueError('Invalid S3 laboratory configuration')
        self.client=client
        self.bucket=bucket
        self.owner=owner

    def put_verified(self,key,stream,expected_size,expected_hash):
        from botocore.exceptions import BotoCoreError,ClientError
        if not isinstance(key,str) or not KEY.fullmatch(key):
            raise ValueError('Invalid object key')
        if type(expected_size) is not int or not 1<=expected_size<=MAX_BYTES:
            raise ValueError('Invalid object size')
        if not isinstance(expected_hash,str) or not re.fullmatch(r'[0-9a-f]{64}',expected_hash):
            raise ValueError('Invalid object hash')
        checksum=base64.b64encode(bytes.fromhex(expected_hash)).decode('ascii')
        target={'Bucket':self.bucket,'Key':key,'ExpectedBucketOwner':self.owner}
        # Snapshot and measure before any external request. Use a single PUT
        # with a full-object checksum and an explicit no-overwrite precondition.
        with tempfile.TemporaryFile() as snapshot:
            measured=LocalObjectStore._measure(stream,expected_size,expected_hash,snapshot)
            snapshot.seek(0)
            try:
                try:
                    self.client.put_object(**target,Body=snapshot,ContentLength=expected_size,
                        ContentType='application/octet-stream',ChecksumSHA256=checksum,
                        IfNoneMatch='*',ServerSideEncryption='AES256')
                except ClientError as exc:
                    # Only a precondition failure can be an idempotent replay.
                    if exc.response.get('ResponseMetadata',{}).get('HTTPStatusCode')!=412:
                        raise
                # Fail closed unless S3 confirms the checksum, size, encryption
                # and single-object checksum semantics. Never trust an ETag.
                head=self.client.head_object(**target,ChecksumMode='ENABLED')
                if (head.get('ContentLength')!=expected_size or head.get('ChecksumSHA256')!=checksum
                    or head.get('ChecksumType') not in (None,'FULL_OBJECT')
                    or head.get('ServerSideEncryption')!='AES256'):
                    raise IntegrityError('Stored object integrity mismatch')
            except (ClientError,BotoCoreError) as exc:
                raise OSError('Object storage unavailable') from None
        return measured

    def read_verified(self,key,output,expected_size,expected_hash):
        from botocore.exceptions import BotoCoreError,ClientError
        if not isinstance(key,str) or not KEY.fullmatch(key):
            raise ValueError('Invalid object key')
        if type(expected_size) is not int or not 1<=expected_size<=MAX_BYTES:
            raise ValueError('Invalid object size')
        if not isinstance(expected_hash,str) or not re.fullmatch(r'[0-9a-f]{64}',expected_hash):
            raise ValueError('Invalid object hash')
        checksum=base64.b64encode(bytes.fromhex(expected_hash)).decode('ascii')
        try:
            response=self.client.get_object(Bucket=self.bucket,Key=key,
                ExpectedBucketOwner=self.owner,ChecksumMode='ENABLED')
            body=response['Body']
            try:
                if (response.get('ContentLength')!=expected_size
                    or response.get('ChecksumSHA256')!=checksum
                    or response.get('ChecksumType') not in (None,'FULL_OBJECT')
                    or response.get('ServerSideEncryption')!='AES256'):
                    raise IntegrityError('Stored object integrity mismatch')
                return LocalObjectStore._measure(body,expected_size,expected_hash,output)
            finally:
                body.close()
        except (ClientError,BotoCoreError) as exc:
            raise OSError('Object storage unavailable') from None


def build_s3_store(bucket,owner,region):
    """Dedicated AWS credential chain, no custom endpoints or SDK retries."""
    import boto3
    from botocore.config import Config
    if not isinstance(region,str) or not re.fullmatch(r'[a-z]{2}(?:-[a-z]+)+-[0-9]+',region):
        raise ValueError('Invalid AWS region')
    client=boto3.client('s3',region_name=region,config=Config(
        connect_timeout=5,read_timeout=45,retries={'total_max_attempts':1,'mode':'standard'},
        ignore_configured_endpoint_urls=True,signature_version='s3v4'))
    return S3ObjectStore(client,bucket,owner)
