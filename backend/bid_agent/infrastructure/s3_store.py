"""S3-compatible object storage with a local cache so callers can still use paths."""
from __future__ import annotations

import hashlib
import hmac
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from typing import BinaryIO
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from bid_agent.core.settings import MAX_UPLOAD_BYTES, STORAGE_DIR
from bid_agent.infrastructure.object_store import LocalObjectStore

_EMPTY = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
# Serialize in-process cache fill + replace so concurrent readers never open a target
# mid-MoveFileEx (Windows raises transient PermissionError on both sides).
_CACHE_FILL_LOCK = threading.RLock()


class S3ConfigError(ValueError):
    pass


class S3ObjectStore:
    def __init__(self, *, endpoint: str, bucket: str, access_key: str, secret_key: str,
                 region: str = 'us-east-1', cache: LocalObjectStore | None = None):
        if not all([endpoint, bucket, access_key, secret_key]):
            raise S3ConfigError('S3 需要 BID_S3_ENDPOINT、BID_S3_BUCKET、BID_S3_ACCESS_KEY、BID_S3_SECRET_KEY')
        self.endpoint = endpoint.rstrip('/')
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region or 'us-east-1'
        self.cache = cache or LocalObjectStore(STORAGE_DIR / 's3-cache', MAX_UPLOAD_BYTES)
        self.mode = 's3'

    def put(self, stream: BinaryIO, filename: str) -> dict:
        stored = self.cache.put(stream, filename)
        body = self.cache.path(stored['object_key']).read_bytes()
        self._request('PUT', stored['object_key'], body, stored['media_type'])
        return stored

    def path(self, key: str) -> Path:
        target = self.cache.path(key)
        expected = _key_digest(key)
        if _cache_matches(target, expected):
            return target
        with _CACHE_FILL_LOCK:
            if _cache_matches(target, expected):
                return target
            payload = self._request('GET', key)
            if hashlib.sha256(payload).hexdigest() != expected:
                raise S3ConfigError('S3 对象内容与保存的 SHA-256 不一致')
            if _cache_matches(target, expected):
                return target
            target.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temp_name = tempfile.mkstemp(
                prefix=f'.{target.name}.', suffix='.part', dir=str(target.parent),
            )
            temporary = Path(temp_name)
            try:
                with os.fdopen(descriptor, 'wb') as handle:
                    handle.write(payload)
                for attempt in range(4):
                    try:
                        os.replace(temporary, target)
                        break
                    except PermissionError:
                        if _cache_matches(target, expected):
                            break
                        if attempt == 3:
                            raise
                        time.sleep(0.02 * (attempt + 1))
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            for attempt in range(4):
                if _cache_matches(target, expected):
                    return target
                time.sleep(0.02 * (attempt + 1))
            return target

    def _request(self, method: str, key: str, body: bytes = b'', content_type: str = 'application/octet-stream') -> bytes:
        parts = urlsplit(self.endpoint)
        host = parts.netloc
        canonical_uri = '/' + quote(self.bucket, safe='') + '/' + quote(key, safe='/')
        payload_hash = hashlib.sha256(body).hexdigest() if body else _EMPTY
        now = datetime.now(timezone.utc)
        amzdate = now.strftime('%Y%m%dT%H%M%SZ')
        datestamp = now.strftime('%Y%m%d')
        headers = {
            'host': host,
            'x-amz-content-sha256': payload_hash,
            'x-amz-date': amzdate,
        }
        if method == 'PUT':
            headers['content-type'] = content_type
        signed_headers = ';'.join(sorted(headers))
        canonical_headers = ''.join(f'{name}:{headers[name]}\n' for name in sorted(headers))
        canonical = '\n'.join([method, canonical_uri, '', canonical_headers, signed_headers, payload_hash])
        scope = f'{datestamp}/{self.region}/s3/aws4_request'
        string_to_sign = '\n'.join([
            'AWS4-HMAC-SHA256', amzdate, scope, hashlib.sha256(canonical.encode()).hexdigest(),
        ])
        signing_key = _derive(self.secret_key, datestamp, self.region)
        signature = hmac.new(signing_key, string_to_sign.encode(), hashlib.sha256).hexdigest()
        authorization = (
            f'AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, '
            f'SignedHeaders={signed_headers}, Signature={signature}'
        )
        url = f'{self.endpoint}{canonical_uri}'
        request = Request(url, data=body if method == 'PUT' else None, method=method)
        for name, value in headers.items():
            if name != 'host':
                request.add_header(name, value)
        request.add_header('Authorization', authorization)
        request.add_header('Date', formatdate(usegmt=True))
        try:
            with urlopen(request, timeout=60) as response:
                return response.read()
        except HTTPError as exc:
            detail = exc.read().decode('utf-8', 'replace')[:300]
            raise S3ConfigError(f'S3 {method} 失败：{exc.code} {detail}') from exc


def build_s3_store() -> S3ObjectStore:
    return S3ObjectStore(
        endpoint=os.getenv('BID_S3_ENDPOINT', '').strip(),
        bucket=os.getenv('BID_S3_BUCKET', '').strip(),
        access_key=os.getenv('BID_S3_ACCESS_KEY', '').strip(),
        secret_key=os.getenv('BID_S3_SECRET_KEY', '').strip(),
        region=os.getenv('BID_S3_REGION', 'us-east-1').strip() or 'us-east-1',
    )


def _key_digest(key: str) -> str:
    return Path(key).stem


def _cache_matches(target: Path, expected: str) -> bool:
    try:
        return target.is_file() and _file_sha256(target) == expected
    except OSError:
        return False


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _derive(secret: str, datestamp: str, region: str) -> bytes:
    def step(key: bytes, value: str) -> bytes:
        return hmac.new(key, value.encode(), hashlib.sha256).digest()
    return step(step(step(step(('AWS4' + secret).encode(), datestamp), region), 's3'), 'aws4_request')
