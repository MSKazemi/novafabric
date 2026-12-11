"""A bucket with no Object Lock configuration is reported as such, not as a connection error.

``NovaObjectStore.inspect_object_lock`` recognised S3's "no Object Lock configuration"
error only by the exception's *class name*. botocore raises a plain ``ClientError``
for that code (S3's service model names no exception for it; the code lives in
``exc.response["Error"]["Code"]``), so the check never matched a real bucket: the raw
``ClientError`` escaped, ``nova storage validate`` printed "Error connecting to S3" and
``GET /api/storage/validate`` returned ``error_class: ClientError`` instead of
``ObjectLockNotSupportedError``. The old unit test used a hand-made exception class
whose name contained the code, which real boto3 never raises.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.storage.nova_object_store import (
    NovaObjectStore,
    ObjectLockNotSupportedError,
    _is_no_object_lock_error,
)


class _ClientErrorLike(Exception):
    """Shape of ``botocore.exceptions.ClientError``: the S3 code is in ``response``."""

    def __init__(self, code: str | None, response: Any = None) -> None:
        super().__init__(f"An error occurred ({code}) when calling the operation")
        self.response = (
            response if response is not None else {"Error": {"Code": code, "Message": "x"}}
        )


def _store_raising(exc: Exception) -> NovaObjectStore:
    client = MagicMock()
    client.get_bucket_object_lock_configuration.side_effect = exc
    store = NovaObjectStore(bucket="b")
    store._client = client
    return store


@pytest.mark.parametrize(
    "code", ["ObjectLockConfigurationNotFoundError", "NoSuchObjectLockConfiguration"]
)
def test_the_error_code_in_the_response_is_recognised(code: str) -> None:
    with pytest.raises(ObjectLockNotSupportedError, match="no Object Lock configuration"):
        _store_raising(_ClientErrorLike(code)).inspect_object_lock()


def test_a_real_botocore_client_error_is_recognised() -> None:
    exceptions = pytest.importorskip("botocore.exceptions")
    exc = exceptions.ClientError(
        {"Error": {"Code": "ObjectLockConfigurationNotFoundError", "Message": "none"}},
        "GetObjectLockConfiguration",
    )
    assert type(exc).__name__ == "ClientError"  # the class name carries no code
    with pytest.raises(ObjectLockNotSupportedError):
        _store_raising(exc).validate()


@pytest.mark.parametrize("code", ["AccessDenied", "NoSuchBucket", None, ""])
def test_other_errors_are_not_reported_as_missing_object_lock(code: str | None) -> None:
    exc = _ClientErrorLike(code)
    with pytest.raises(_ClientErrorLike):
        _store_raising(exc).inspect_object_lock()


@pytest.mark.parametrize(
    "response",
    [None, "not a dict", {"Error": "not a dict"}, {"Error": {"Code": 42}}, {}],
)
def test_malformed_responses_do_not_match_or_crash(response: Any) -> None:
    exc = _ClientErrorLike("x")
    exc.response = response
    assert _is_no_object_lock_error(exc) is False


def test_a_modeled_exception_class_name_still_matches() -> None:
    class ObjectLockConfigurationNotFoundError(Exception):
        pass

    assert _is_no_object_lock_error(ObjectLockConfigurationNotFoundError("x")) is True


def test_cli_names_the_missing_configuration_not_a_connection_error() -> None:
    store = _store_raising(_ClientErrorLike("ObjectLockConfigurationNotFoundError"))
    with patch("novafabric.storage.nova_object_store.NovaObjectStore", return_value=store):
        result = CliRunner().invoke(app, ["storage", "validate", "--bucket", "b"])
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "no Object Lock configuration" in result.output
    assert "Error connecting to S3" not in result.output
