"""``compare_run``, the registry, score, feedback and run lookup calls refuse a Databricks address.

MLflow sends a Databricks request with the Databricks SDK, which follows redirects whatever
``MLFLOW_ALLOW_HTTP_REDIRECTS`` says, so "no redirect is followed" cannot be kept there.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from interop.test_mlflow_sync import _capsule
from interop.test_mlflow_sync_redirects import DATABRICKS, ENDPOINTS, TOKEN, servers
from novafabric.adapters.mlflow import lookup_run
from novafabric.interop.mlflow_compare import compare_run
from novafabric.interop.mlflow_feedback import import_feedback
from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_registry import (
    RegisteredModelRef,
    check_registered_model,
    read_registered_model,
)
from novafabric.interop.mlflow_registry_attest import attest_model_version
from novafabric.interop.mlflow_scores import ScoreReceipt, check_score_receipt, score_receipt

__all__ = ["servers"]  # a fixture, used by name

RUN_ID = "a" * 32


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    return _capsule(tmp_path)


def _ref(source: str = "databricks") -> RegisteredModelRef:
    return RegisteredModelRef(
        registry="mlflow",
        name="credit",
        version="1",
        alias="champion",
        resolved_at="2026-01-01T00:00:00+00:00",
        registry_source=source,
    )


def _compare(capsule: Path, uri: str | None, client: Any = None) -> Any:
    return compare_run(capsule, RUN_ID, tracking_uri=uri, client=client)


def _read(capsule: Path, uri: str | None, client: Any = None) -> Any:
    return read_registered_model("credit", version="1", registry_uri=uri, client=client)


def _check(capsule: Path, uri: str | None, client: Any = None) -> Any:
    return check_registered_model(_ref(), registry_uri=uri, client=client)


def _attest(capsule: Path, uri: str | None, client: Any = None) -> Any:
    return attest_model_version(
        capsule, "credit", "1", signer=None, registry_uri=uri, client=client
    )


def _score(capsule: Path, uri: str | None, client: Any = None) -> Any:
    return score_receipt(capsule, RUN_ID, tracking_uri=uri, client=client)


def _check_scores(capsule: Path, uri: str | None, client: Any = None) -> Any:
    receipt = ScoreReceipt(
        mlflow_trace_id=RUN_ID,
        capsule_run_id=RUN_ID,
        capsule_digest="sha256:" + "0" * 64,
        seal_status="absent",
        dataset="unknown",
        dataset_revision="unknown",
        dataset_split="unknown",
        scores=(),
        created_at="2026-01-01T00:00:00+00:00",
    )
    return check_score_receipt(receipt, tracking_uri=uri, client=client)


def _import(capsule: Path, uri: str | None, client: Any = None) -> Any:
    return import_feedback(capsule, RUN_ID, tracking_uri=uri, client=client)


CALLS = [_compare, _read, _check, _attest, _score, _check_scores, _import]


class Untouched:
    """A client made for Databricks. Any call on it is a failure of the refusal."""

    def __init__(self, uri: str) -> None:
        self.tracking_uri = self._registry_uri = uri
        self.asked: list[str] = []

    def __getattr__(self, name: str) -> Any:
        def call(*_: Any, **__: Any) -> Any:
            self.asked.append(name)
            raise AssertionError(name)

        return call


@pytest.mark.parametrize("act", CALLS)
@pytest.mark.parametrize("uri", [*DATABRICKS, "uc:databricks-uc"])
def test_a_databricks_address_is_refused_before_a_client_is_made(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, uri: str, act: Any
) -> None:
    built: list[str] = []
    monkeypatch.setitem(
        sys.modules,
        "mlflow.tracking",
        SimpleNamespace(MlflowClient=lambda tracking_uri, **_: built.append(tracking_uri)),
    )

    with pytest.raises(MlflowLinkError, match="Databricks"):
        act(capsule, uri)

    assert built == []


@pytest.mark.parametrize("act", CALLS)
def test_a_client_made_for_databricks_is_refused(capsule: Path, act: Any) -> None:
    client = Untouched("databricks://profile")

    with pytest.raises(MlflowLinkError, match="Databricks"):
        act(capsule, None, client)

    assert client.asked == []


class TrackingOnly(Untouched):
    """A wrapper that says only where it tracks: it has no ``_registry_uri``."""

    def __init__(self, uri: str) -> None:
        self.tracking_uri = uri
        self.asked: list[str] = []

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return super().__getattr__(name)


@pytest.mark.parametrize("act", [_read, _check, _attest])
def test_a_wrapper_that_tracks_on_databricks_is_refused(capsule: Path, act: Any) -> None:
    client = TrackingOnly("databricks")

    with pytest.raises(MlflowLinkError, match="Databricks"):
        act(capsule, None, client)

    assert client.asked == []


@pytest.mark.parametrize("act", CALLS)
def test_a_databricks_address_contacts_nothing_against_a_real_local_mlflow(
    capsule: Path,
    servers: tuple[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
    act: Any,
) -> None:
    pytest.importorskip("mlflow.tracking")
    host, target = servers
    monkeypatch.setenv("DATABRICKS_HOST", host.uri)
    monkeypatch.setenv("DATABRICKS_TOKEN", TOKEN)
    host.redirect = ENDPOINTS["get_run"]

    with pytest.raises(MlflowLinkError, match="Databricks"):
        act(capsule, "databricks")

    assert (host.requests, target.requests) == ([], [])


@pytest.mark.parametrize("uri", [*DATABRICKS, "uc:databricks-uc"])
def test_a_run_lookup_on_databricks_is_not_made(
    monkeypatch: pytest.MonkeyPatch, uri: str
) -> None:
    built: list[str] = []
    monkeypatch.setitem(
        sys.modules,
        "mlflow.tracking",
        SimpleNamespace(MlflowClient=lambda tracking_uri, **_: built.append(tracking_uri)),
    )

    result = lookup_run(RUN_ID, tracking_uri=uri)

    assert (result.status, result.exists) == ("unavailable", None)
    assert built == []


def test_a_run_lookup_with_a_databricks_client_asks_nothing() -> None:
    client = Untouched("databricks://profile")

    assert lookup_run(RUN_ID, client=client).status == "unavailable"
    assert client.asked == []
