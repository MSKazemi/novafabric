"""An in-process stand-in for the few S3 calls the server capsule store makes."""

from __future__ import annotations

import io
from collections.abc import Callable
from typing import Any


class FakeClientError(Exception):
    """Shaped like botocore's ``ClientError``: the S3 code is in ``response``."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


class FakeS3:
    """One bucket in a dict. ``fail`` raises before an operation; ``after`` runs after it."""

    def __init__(self, *, page_size: int = 2, honours_if_none_match: bool = True) -> None:
        self.objects: dict[str, bytes] = {}
        self.page_size = page_size
        self.honours_if_none_match = honours_if_none_match
        self.calls: list[tuple[str, str]] = []
        self.fail: Callable[[str, str], Exception | None] = lambda _op, _key: None
        self.after: Callable[[str, str], None] = lambda _op, _key: None

    def _begin(self, operation: str, key: str) -> None:
        self.calls.append((operation, key))
        error = self.fail(operation, key)
        if error is not None:
            raise error

    def put_object(
        self, *, Bucket: str, Key: str, Body: Any, IfNoneMatch: str | None = None
    ) -> dict[str, Any]:
        self._begin("put", Key)
        if IfNoneMatch == "*" and self.honours_if_none_match and Key in self.objects:
            raise FakeClientError("PreconditionFailed", 412)
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.read()
        self.after("put", Key)
        return {"ETag": '"fake"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._begin("get", Key)
        if Key not in self.objects:
            raise FakeClientError("NoSuchKey", 404)
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(
        self,
        *,
        Bucket: str,
        Prefix: str = "",
        MaxKeys: int | None = None,
        ContinuationToken: str | None = None,
    ) -> dict[str, Any]:
        self._begin("list", Prefix)
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        if ContinuationToken is not None:
            keys = [k for k in keys if k > ContinuationToken]
        size = min(self.page_size, MaxKeys or self.page_size)
        page = keys[:size]
        answer: dict[str, Any] = {
            "Contents": [{"Key": k} for k in page],
            "IsTruncated": len(keys) > size,
        }
        if answer["IsTruncated"]:
            answer["NextContinuationToken"] = page[-1]
        return answer

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._begin("delete", Key)
        self.objects.pop(Key, None)
        return {}
