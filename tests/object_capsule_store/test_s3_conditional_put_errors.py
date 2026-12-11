"""S3 conditional PUT: only "the key exists" is a ``ConditionalPutConflict``.

The classifier matched ``"412"`` anywhere in ``str(exc)``. botocore's timeout and
connection errors carry the request URL, object key included, and chain keys are
``_capsule_log/<tenant>/<run_id>/<10-digit version>.json`` -- so a failed write to
version 412 (or under a UUID containing ``412``) was retried as a lost race and
finally reported as ``ChainCommitConflict``, with the real error gone.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from novafabric.object_capsule_store.worm.base import ConditionalPutConflict
from novafabric.object_capsule_store.worm.s3 import S3WormAdapter

KEY = "_capsule_log/t-1/9f412c0e-0000-4000-8000-000000000412/0000000412.json"


class _ClientError(Exception):
    """Shape of ``botocore.exceptions.ClientError``: message plus ``response`` dict."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(f"An error occurred ({code}) when calling the PutObject operation")
        self.response = {
            "Error": {"Code": code, "Message": "x"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class _ReadTimeout(Exception):
    """Shape of ``botocore.exceptions.ReadTimeoutError``: URL in the text, no response."""

    def __init__(self, url: str) -> None:
        super().__init__(f'Read timeout on endpoint URL: "{url}"')


def _adapter(exc: Exception | None) -> S3WormAdapter:
    client = MagicMock()
    if exc is None:
        client.put_object.return_value = {"ETag": '"etag-1"'}
    else:
        client.put_object.side_effect = exc
    return S3WormAdapter("bucket", client=client)


def test_success_returns_etag() -> None:
    assert _adapter(None).put_log_object_if_absent(KEY, b"{}") == '"etag-1"'


@pytest.mark.parametrize(
    ("code", "status"),
    [("PreconditionFailed", 412), ("ConditionalRequestFailed", 412), ("SomethingElse", 412)],
    ids=["precondition-failed", "conditional-request-failed", "status-412-only"],
)
def test_key_exists_is_a_conflict(code: str, status: int) -> None:
    with pytest.raises(ConditionalPutConflict) as info:
        _adapter(_ClientError(code, status)).put_log_object_if_absent(KEY, b"{}")
    assert info.value.key == KEY


def test_timeout_with_412_in_the_url_is_not_a_conflict() -> None:
    url = f"https://bucket.s3.amazonaws.com/{KEY}"
    assert "412" in url  # the trap the old substring match fell into
    with pytest.raises(_ReadTimeout):
        _adapter(_ReadTimeout(url)).put_log_object_if_absent(KEY, b"{}")


@pytest.mark.parametrize(
    "exc",
    [_ClientError("AccessDenied", 403), _ClientError("SlowDown", 503), TimeoutError("412")],
    ids=["access-denied", "throttled", "bare-timeout-text-412"],
)
def test_other_errors_propagate_unchanged(exc: Exception) -> None:
    with pytest.raises(type(exc)):
        _adapter(exc).put_log_object_if_absent(KEY, b"{}")


def test_response_without_dicts_is_not_a_conflict() -> None:
    exc = Exception("412 PreconditionFailed")
    exc.response = {"Error": "PreconditionFailed", "ResponseMetadata": None}  # type: ignore[attr-defined]
    with pytest.raises(Exception, match="412") as info:
        _adapter(exc).put_log_object_if_absent(KEY, b"{}")
    assert not isinstance(info.value, ConditionalPutConflict)
