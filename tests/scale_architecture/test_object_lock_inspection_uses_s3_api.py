"""The Object Lock inspection calls an operation that S3's API model has.

The store is given a real boto3 S3 client, which has no attribute for an operation
botocore does not model, and a ``Stubber``, which checks the request and the response
against that model and answers without any network traffic.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from novafabric.storage.nova_object_store import (
    NovaObjectStore,
    ObjectLockNotSupportedError,
)

boto3 = pytest.importorskip("boto3")
stub = pytest.importorskip("botocore.stub")


@pytest.fixture
def stubbed() -> Iterator[tuple[NovaObjectStore, Any]]:
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    store = NovaObjectStore(bucket="test-bucket")
    store._client = client
    with stub.Stubber(client) as stubber:
        yield store, stubber
        stubber.assert_no_pending_responses()


def test_default_retention_is_read_from_the_s3_response(
    stubbed: tuple[NovaObjectStore, Any],
) -> None:
    store, stubber = stubbed
    stubber.add_response(
        "get_object_lock_configuration",
        {
            "ObjectLockConfiguration": {
                "ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 30}},
            }
        },
        {"Bucket": "test-bucket"},
    )

    info = store.validate()

    assert info["object_lock"] == "COMPLIANCE"
    assert info["default_retention"] == {"days": 30, "years": None}


def test_missing_configuration_is_named(stubbed: tuple[NovaObjectStore, Any]) -> None:
    store, stubber = stubbed
    stubber.add_client_error(
        "get_object_lock_configuration",
        service_error_code="ObjectLockConfigurationNotFoundError",
        service_message="Object Lock configuration does not exist for this bucket",
        http_status_code=404,
        expected_params={"Bucket": "test-bucket"},
    )

    with pytest.raises(ObjectLockNotSupportedError, match="no Object Lock configuration"):
        store.inspect_object_lock()
