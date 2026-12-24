"""A cost total over runs never leaves an unreadable ``model-calls.jsonl`` out silently.

ADR-0234 D2: a total over some runs is not the total. A run with no
``model-calls.jsonl`` made no model call and is not an error; a file that is
present but refused (a link, a directory) or unreadable is.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.cli.main import app
from novafabric.cost import clickhouse_store
from novafabric.serve.app import _cost_report_from_capsules
from novafabric.session import add_member, new_session, save_session

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

_TOKEN = "test-token-" + "1234567890abcdef"
_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {_TOKEN}"}


def _record() -> dict[str, Any]:
    return {
        "gen_ai.request.model": "gpt-4o",
        "gen_ai.usage.input_tokens": 10,
        "gen_ai.usage.output_tokens": 5,
        "nova.cost": {"amount": 0.5, "currency": "USD"},
        "started_at": datetime.now(tz=timezone.utc).isoformat(),
    }


def _run(base: Path, run_id: str, stream: str) -> Path:
    """A capsule whose ``model-calls.jsonl`` is ``ok``, ``none``, ``link`` or ``dir``."""
    cdir = base / run_id
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(
        yaml.dump({"run_id": run_id, "created_at": "2026-01-01T00:00:00Z"}), encoding="utf-8"
    )
    calls = cdir / "model-calls.jsonl"
    if stream == "ok":
        calls.write_text(json.dumps(_record()) + "\n", encoding="utf-8")
    elif stream == "dir":
        calls.mkdir()
    elif stream == "link":
        target = base.parent / f"{run_id}.jsonl"
        target.write_text(json.dumps(_record()) + "\n", encoding="utf-8")
        calls.symlink_to(target)
    return cdir


def _report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base: Path
) -> dict[str, Any]:
    monkeypatch.setenv("NOVA_EVIDENCE_DUCKDB_PATH", str(tmp_path / "no" / "e.duckdb"))
    monkeypatch.delenv("NOVA_CLICKHOUSE_URL", raising=False)
    server = create_app(
        token=_TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(server) as client:
        body: dict[str, Any] = client.get("/api/cost/report", headers=_HEADERS).json()
    return body


@pytest.mark.parametrize("stream", ["link", "dir"])
def test_unreadable_run_is_named_and_not_counted(tmp_path: Path, stream: str) -> None:
    base = tmp_path / "runs"
    _run(base, "good", "ok")
    _run(base, "bad", stream)
    unreadable: list[str] = []
    report = _cost_report_from_capsules(base, 7, None, None, unreadable)
    assert report["gpt-4o"]["calls"] == 1
    assert unreadable == ["bad"]


def test_run_without_model_calls_is_not_an_error(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    _run(base, "good", "ok")
    _run(base, "quiet", "none")
    unreadable: list[str] = []
    _cost_report_from_capsules(base, 7, None, None, unreadable)
    assert unreadable == []


def test_endpoint_says_the_total_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "runs"
    _run(base, "good", "ok")
    _run(base, "bad", "link")
    body = _report(tmp_path, monkeypatch, base)
    assert body["totals"]["cost_usd"] == 0.5
    assert body["totals"]["unreadable_runs"] == 1
    assert body["totals"]["tokens_are_lower_bound"] is True
    assert body["aggregate"]["computable"] is True
    notes = body["aggregate"]["notes"]
    assert notes["unreadable_runs"] == 1 and notes["cost_is_lower_bound"] is True


def test_endpoint_states_no_total_when_nothing_else_is_priced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "runs"
    _run(base, "bad", "dir")
    body = _report(tmp_path, monkeypatch, base)
    assert body["totals"]["cost_usd"] is None
    assert body["totals"]["unreadable_runs"] == 1
    assert body["aggregate"]["computable"] is False


def test_endpoint_complete_total_carries_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "runs"
    _run(base, "good", "ok")
    _run(base, "quiet", "none")
    body = _report(tmp_path, monkeypatch, base)
    assert "unreadable_runs" not in body["totals"]
    assert body["totals"]["tokens_are_lower_bound"] is False


def test_ingest_fails_an_unreadable_run_and_takes_one_without_calls(tmp_path: Path) -> None:
    base = tmp_path / "runs"
    bad = _run(base, "bad", "link")
    quiet = _run(base, "quiet", "none")
    client = MagicMock()
    client.query.return_value.result_rows = []
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        with pytest.raises(CapsuleRequiredFileError):
            clickhouse_store.ingest_capsule("bad", bad)
        assert clickhouse_store.ingest_capsule("quiet", quiet) == 0
        assert clickhouse_store.ingest_all_capsules(base) == {"bad": -1, "quiet": 0}
    # No cost row is written; the unreadable run alone is marked.
    assert {c.args[0] for c in client.insert.call_args_list} == {"nova.cost_unread_runs"}
    assert {c.args[1][0][1] for c in client.insert.call_args_list} == {"bad"}


@pytest.mark.parametrize(("stream", "unreadable"), [("link", 1), ("none", 0), ("ok", 0)])
def test_session_show_says_a_turn_could_not_be_read(
    tmp_path: Path, stream: str, unreadable: int
) -> None:
    caps = tmp_path / "caps"
    manifest = new_session()
    save_session(manifest, root=tmp_path)
    add_member(manifest, _run(caps, "run-1", stream), root=tmp_path)
    save_session(manifest, root=tmp_path)
    args = ["session", "show", manifest.session_id, "--session-dir", str(tmp_path),
            "--capsule-dir", str(caps)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert ("could not be read" in result.output) is bool(unreadable)
    result = CliRunner().invoke(app, [*args, "--json"])
    # The warning about the turn goes to stderr, which ``output`` mixes in.
    assert json.loads(result.stdout)["stats"]["cost_unreadable_members"] == unreadable


def _ch_client(unread: int) -> MagicMock:
    """A ClickHouse client with no cost rows and *unread* marked runs."""
    client = MagicMock()
    client.query.return_value.result_rows = []
    client.command.return_value = unread
    return client


@pytest.mark.parametrize(("unread", "warned"), [(2, True), (0, False)])
def test_cli_report_says_runs_were_not_read(
    monkeypatch: pytest.MonkeyPatch, unread: int, warned: bool
) -> None:
    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "http://127.0.0.1:1/nova")
    with patch.object(clickhouse_store, "_get_client", return_value=_ch_client(unread)):
        result = CliRunner().invoke(app, ["cost", "report", "--format", "json"])
    assert result.exit_code == 0, result.output
    assert ("2 run(s) could not be read" in result.output) is warned


@pytest.mark.parametrize("unread", [1, 0])
def test_clickhouse_endpoint_states_no_total_over_unread_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unread: int
) -> None:
    client = MagicMock()
    client.query.return_value.result_rows = []
    client.command.return_value = unread
    server = create_app(token=_TOKEN, capsule_dir=tmp_path, static_mounted_by_caller=True)
    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "http://127.0.0.1:1/nova")
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        with TestClient(server) as http:
            body = http.get("/api/cost/report", headers=_HEADERS).json()
    assert body["aggregate"]["computable"] is not bool(unread)
    assert (body["totals"]["cost_usd"] is None) is bool(unread)
    assert body["totals"].get("unreadable_runs", 0) == unread
