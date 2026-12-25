"""Library and OS error text never reaches a ``nova serve`` response body.

A failure from a driver, a client library or the filesystem is logged with a
reference; the response names the operation and the reference only. NovaFabric's
own validation and refusal messages are still returned as written.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import _kg_status_public, create_app  # noqa: E402
from novafabric.serve.safe_errors import client_error_text, withheld_text  # noqa: E402

TOKEN = "test-token-safe-errors"
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}

# What a driver or OS error can carry: a connection string with a password,
# a server path, a hostname.
DSN_PASSWORD = "S3cretPw-7731"
SECRET_DSN = f"postgresql://nova:{DSN_PASSWORD}@db.internal.example:5432/nova"
SECRET_PATH = "/srv/nova-private/keys/ed25519.pem"
QUERY_TOKEN = "tok-9f8e7d6c5b4a"
LIBPQ_PASSWORD = "libpqPw-4412"
BEARER = "eyBearerValue0123456789"

_REF = re.compile(r"error ref ([0-9a-f]{12})")


def _ref(text: str) -> str:
    m = _REF.search(text)
    assert m, text
    return m.group(1)


# ---------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------


def test_a_library_error_is_withheld_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    exc = OSError(13, "Permission denied", SECRET_PATH)
    with caplog.at_level(logging.ERROR, logger="novafabric.serve.safe_errors"):
        text = client_error_text(exc, where="report generation")
    assert SECRET_PATH not in text
    assert text.startswith("report generation failed")
    ref = _ref(text)
    [record] = [r for r in caplog.records if ref in r.getMessage()]
    assert record.levelno == logging.ERROR
    # The operator gets the type, the message and the traceback in the log.
    assert "PermissionError" in record.getMessage()
    assert SECRET_PATH in record.getMessage()


def test_secrets_in_the_exception_are_redacted_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail() -> None:
        try:
            raise ConnectionError(f"bearer: Bearer {BEARER} rejected")
        except ConnectionError as cause:
            raise RuntimeError(
                f"could not connect to {SECRET_DSN}?sslmode=require&token={QUERY_TOKEN} "
                f"(host=db password={LIBPQ_PASSWORD})"
            ) from cause

    with caplog.at_level(logging.ERROR, logger="novafabric.serve.safe_errors"):
        try:
            fail()
        except RuntimeError as exc:
            text = client_error_text(exc, where="database upgrade")
    ref = _ref(text)
    logged = caplog.text
    assert ref in logged
    assert "Traceback" in logged and "RuntimeError" in logged  # still diagnosable
    assert "db.internal.example" in logged
    for secret in (DSN_PASSWORD, QUERY_TOKEN, LIBPQ_PASSWORD, BEARER):
        assert secret not in logged, secret
        assert secret not in text, secret


def test_a_key_body_without_its_begin_line_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    body = ("MIIEvQ" + "IBADANBgkqhkiG9w0BAQEFAASCBKcwgg" + "SjAgEAAoIBAQ", "AbC" + "d9w==")
    exc = ValueError("bad key:\n" + "\n".join(body) + "\n-----END " + "PRIVATE KEY-----")
    with caplog.at_level(logging.ERROR, logger="novafabric.serve.safe_errors"):
        try:
            raise exc  # with a traceback, the log text does not start at the message
        except ValueError as raised:
            client_error_text(raised, where="loading a key")
    assert "bad key:" in caplog.text
    for secret in body:
        assert secret not in caplog.text


def test_each_failure_gets_its_own_reference() -> None:
    a = client_error_text(RuntimeError(SECRET_DSN), where="x")
    b = client_error_text(RuntimeError(SECRET_DSN), where="x")
    assert _ref(a) != _ref(b)


def test_an_import_error_says_so_without_its_text() -> None:
    exc = ImportError(f"cannot import name 'KGStore' from 'novafabric.kg.store' ({SECRET_PATH})")
    text = client_error_text(exc, where="KG status")
    assert SECRET_PATH not in text
    assert "optional dependency could not be imported" in text
    _ref(text)


def test_the_text_never_comes_from_the_exception() -> None:
    """No allowlist: even an exception carrying a harmless message is withheld."""
    text = client_error_text(ValueError("title is required"), where="opening an incident")
    assert "title is required" not in text
    assert text.startswith("opening an incident failed")


def test_withheld_text_logs_the_detail_redacted(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR, logger="novafabric.serve.safe_errors"):
        text = withheld_text(f"IO exception: {SECRET_PATH} via {SECRET_DSN}", where="KG status")
    assert SECRET_PATH not in text and SECRET_DSN not in text
    assert _ref(text) in caplog.text and SECRET_PATH in caplog.text
    assert DSN_PASSWORD not in caplog.text


def test_kg_status_returns_only_known_fields() -> None:
    status = {
        "store": "kuzu",
        "store_health": "error",
        "error": f"IO exception: {SECRET_PATH}",
        "db_path": "/x/kg",
        "extra": "not copied",
    }
    public = _kg_status_public(status)
    assert set(public) == {"store", "store_health", "error", "db_path"}
    assert SECRET_PATH not in public["error"]
    _ref(public["error"])
    healthy = {"store": "kuzu", "store_health": "ok", "edge_count": 3, "node_counts": {"a": 1}}
    assert _kg_status_public(healthy) == healthy


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_RATCHET_DIR", str(home / "ratchet"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    runs = tmp_path / "runs"
    runs.mkdir()
    app = create_app(
        capsule_dir=runs, token=TOKEN, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c


def test_report_route_withholds_a_driver_error(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def boom(*_a: Any, **_k: Any) -> str:
        raise RuntimeError(f"could not connect to {SECRET_DSN}")

    monkeypatch.setattr("novafabric.report.generator.generate_report", boom)
    with caplog.at_level(logging.ERROR, logger="novafabric.serve.safe_errors"):
        r = client.get("/api/report?format=json", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert DSN_PASSWORD not in r.text and "db.internal" not in r.text
    ref = _ref(body["note"])
    assert ref in caplog.text
    assert DSN_PASSWORD not in caplog.text


def test_ratchet_status_keeps_its_own_message(client: TestClient) -> None:
    r = client.get("/api/seal/ratchet/status?node_id=node-a", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "no ratchet state for node 'node-a'" in body["error"]


def test_a_corrupt_ratchet_state_is_named_by_file_name_only(
    client: TestClient, tmp_path: Path
) -> None:
    state_dir = tmp_path / "home" / "ratchet"
    state_dir.mkdir(parents=True)
    (state_dir / "node-b.json").write_text("{not json", encoding="utf-8")
    r = client.get("/api/seal/ratchet/status?node_id=node-b", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "corrupt ratchet state for node 'node-b' (node-b.json)" in body["error"]
    assert str(state_dir) not in r.text


# ---------------------------------------------------------------------------
# Eval runner hook
# ---------------------------------------------------------------------------


@pytest.fixture
def registered_agent(tmp_db: Path, valid_agent_yaml: Path) -> None:
    from novafabric.registry.service import register_asset
    from novafabric.spec.validator import validate_spec

    register_asset(validate_spec(valid_agent_yaml), valid_agent_yaml, db_path=tmp_db)


def _raising_suite() -> MagicMock:
    ep = MagicMock()
    ep.name = "basic_rca_suite"
    ep.load.return_value = MagicMock(side_effect=OSError(2, "No such file", SECRET_PATH))
    return ep


def test_eval_runner_default_reason_keeps_the_exception(
    tmp_db: Path, registered_agent: None
) -> None:
    """The CLI path is unchanged: the reason carries the exception text."""
    from novafabric.eval.runner import run_evals

    with patch("novafabric.eval.runner.entry_points", return_value=[_raising_suite()]):
        result = run_evals("kube-rca-agent", "v1.0.0", db_path=tmp_db)
    assert SECRET_PATH in result["suites"][0]["reason"]


def test_eval_runner_uses_the_given_reason_builder(tmp_db: Path, registered_agent: None) -> None:
    from novafabric.eval.runner import run_evals

    seen: list[tuple[str, BaseException]] = []

    def builder(suite: str, exc: BaseException) -> str:
        seen.append((suite, exc))
        return client_error_text(exc, where=f"eval suite {suite!r}")

    with patch("novafabric.eval.runner.entry_points", return_value=[_raising_suite()]):
        result = run_evals("kube-rca-agent", "v1.0.0", db_path=tmp_db, suite_error_text=builder)
    reason = result["suites"][0]["reason"]
    assert result["suites"][0]["passed"] is False
    assert SECRET_PATH not in reason
    assert reason.startswith("eval suite 'basic_rca_suite' failed")
    _ref(reason)
    assert [s for s, _ in seen] == ["basic_rca_suite"]
