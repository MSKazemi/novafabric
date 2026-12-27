"""The calls that only read follow no redirect and refuse a Databricks address.

They are ``compare_run`` and the registry, score, feedback and run lookup calls. MLflow sends a Databricks request with the Databricks SDK, which follows redirects whatever
``MLFLOW_ALLOW_HTTP_REDIRECTS`` says, so "no redirect is followed" cannot be kept there.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

from interop.test_mlflow_sync import _capsule
from interop.test_mlflow_sync_redirects import (
    DATABRICKS,
    ENDPOINTS,
    REDIRECTS,
    TOKEN,
    TRACE_ID,
    servers,
)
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


# ── No redirect is followed ──────────────────────────────────────────────────


class SettingReader:
    """Records the redirect setting MLflow would read in each call."""

    def __init__(self) -> None:
        self.held: list[str | None] = []

    def get_run(self, run_id: str) -> Any:
        self.held.append(os.environ.get(REDIRECTS))
        return SimpleNamespace(info=SimpleNamespace(run_id=run_id))

    def get_trace(self, trace_id: str) -> Any:
        self.held.append(os.environ.get(REDIRECTS))
        return SimpleNamespace(info=SimpleNamespace(assessments=[]))


def _lookup(capsule: Path, uri: str | None, client: Any = None) -> Any:
    return lookup_run(RUN_ID, tracking_uri=uri, client=client)


TRACE_READS = [_import, _score, _check_scores]


def _read_trace(act: Any, capsule: Path, uri: str) -> Any:
    if act is _import:
        return import_feedback(capsule, TRACE_ID, tracking_uri=uri)
    if act is _score:
        return score_receipt(capsule, TRACE_ID, tracking_uri=uri)
    empty = score_receipt(capsule, TRACE_ID, client=SettingReader())  # type: ignore[arg-type]
    return check_score_receipt(empty, tracking_uri=uri)


@pytest.mark.parametrize("before", [None, "true"])
@pytest.mark.parametrize("act", [_lookup, *TRACE_READS])
def test_a_read_may_follow_no_redirect(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, act: Any, before: str | None
) -> None:
    monkeypatch.delenv(REDIRECTS, raising=False)
    if before is not None:
        monkeypatch.setenv(REDIRECTS, before)
    client = SettingReader()

    act(capsule, None, client)

    assert client.held == ["false"]
    assert os.environ.get(REDIRECTS) == before


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirected_lookup_sends_nothing_on_against_a_real_local_mlflow(
    servers: tuple[Any, Any], code: int
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    tracking.redirect, tracking.code = ENDPOINTS["get_run"], code

    result = lookup_run(RUN_ID, tracking_uri=tracking.uri)

    assert target.requests == []
    # The target's answer is not the tracking server's, so the run is not reported found.
    assert (result.status, result.exists) == ("unavailable", None)
    method, path, auth, _ = tracking.requests[-1]
    assert urlsplit(path).path == ENDPOINTS["get_run"], method
    assert auth == f"Bearer {TOKEN}"


@pytest.mark.parametrize("code", [302, 307])
@pytest.mark.parametrize("request_name", ["trace_info", "trace"])
@pytest.mark.parametrize("act", TRACE_READS)
def test_a_redirected_trace_read_sends_nothing_on_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[Any, Any], act: Any, request_name: str, code: int
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    tracking.redirect, tracking.code = ENDPOINTS[request_name], code

    refused: MlflowLinkError | None = None
    try:
        _read_trace(act, capsule, tracking.uri)
    except MlflowLinkError as exc:
        refused = exc

    assert target.requests == []
    assert "cannot read the trace" in str(refused)
    method, path, auth, _ = tracking.requests[-1]
    assert urlsplit(path).path == ENDPOINTS[request_name], method
    assert auth == f"Bearer {TOKEN}"


@pytest.mark.parametrize("act", TRACE_READS)
def test_a_trace_read_without_redirects_works_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[Any, Any], act: Any
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers

    _read_trace(act, capsule, tracking.uri)

    assert [urlsplit(path).path for _, path, _, _ in tracking.requests] == [
        ENDPOINTS["trace_info"],
        ENDPOINTS["trace"],
    ]
    assert target.requests == []


def test_a_lookup_without_redirects_works_against_a_real_local_mlflow(
    servers: tuple[Any, Any],
) -> None:
    pytest.importorskip("mlflow.tracking")

    assert lookup_run(RUN_ID, tracking_uri=servers[0].uri).status == "found"
