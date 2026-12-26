"""``POST /api/runs/{run_id}/redact`` stops at the time limit and has then changed nothing."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture import _redaction_limit, secrets  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "time-limit-" + "token-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
ROUTE = "/api/runs/run-1/redact"
SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    cap = tmp_path / "runs" / "run-1"
    (cap / "outputs").mkdir(parents=True)
    (cap / "capsule.yaml").write_text("run_id: run-1\n")
    (cap / "trace.jsonl").write_text(json.dumps({"k": SECRET}) + "\n")
    (cap / "outputs" / "a.txt").write_text(f"key {SECRET}\n")
    return cap


def _client(cap: Path) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN,
            capsule_dir=cap.parent,
            db_path=cap.parents[1] / "registry.db",
            static_dir=None,
            loopback_bind=True,
        )
    )


def _snapshot(cap: Path) -> dict[str, bytes]:
    return {str(p.relative_to(cap)): p.read_bytes() for p in cap.rglob("*") if p.is_file()}


def test_the_limit_is_answered_413_and_nothing_is_written(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_redaction_limit.ENV_TIME_LIMIT, "7")
    client = _client(run)
    before = _snapshot(run)
    held: list[str] = []
    real = _redaction_limit.StagedRedaction.replace

    def _replace(self, ref, data, *, file_mode):  # type: ignore[no-untyped-def]
        real(self, ref, data, file_mode=file_mode)
        held.append(ref)

    monkeypatch.setattr(_redaction_limit.StagedRedaction, "replace", _replace)
    monkeypatch.setattr(_redaction_limit, "_clock", lambda: 1e9 if held else 0.0)
    res = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    assert res.status_code == 413, res.text
    detail = res.json()["detail"]
    assert "time limit of 7 s" in detail
    assert _redaction_limit.ENV_TIME_LIMIT in detail
    assert held == ["trace.jsonl"]
    assert _snapshot(run) == before
    assert any(
        e["action"] == "redact" and e.get("result") == "error" and "time limit" in e["error"]
        for e in audit.read_recent(5)
    )
    # The capsule is free again: the next request is not told a redaction is running.
    monkeypatch.setattr(_redaction_limit, "_clock", lambda: 0.0)
    again = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    assert again.status_code == 200, again.text
    assert not any(SECRET.encode() in data for data in _snapshot(run).values())


def test_an_unusable_limit_stops_the_start(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_redaction_limit.ENV_TIME_LIMIT, "0")
    with pytest.raises(ValueError, match=_redaction_limit.ENV_TIME_LIMIT):
        _client(run)


def test_a_stream_appended_during_the_scan_is_answered_409(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (run / "model-calls.jsonl").write_text('{"clean": 1}\n')
    client = _client(run)
    real = secrets.SecretScannerV0._scan_artifact

    def _scan(self, path, ref, kind):  # type: ignore[no-untyped-def]
        with (run / "model-calls.jsonl").open("a") as fh:
            fh.write(json.dumps({"k": SECRET}) + "\n")
        return real(self, path, ref, kind)

    monkeypatch.setattr(secrets.SecretScannerV0, "_scan_artifact", _scan)
    res = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    assert res.status_code == 409, res.text
    assert not (run / "redaction-proof.json").exists()
    assert SECRET in (run / "outputs" / "a.txt").read_text()


def test_writes_that_stop_part_way_are_answered_as_partial(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(run)
    real = _redaction_limit.replace_capsule_file
    written: list[str] = []

    def _second_fails(root, ref, data, **kwargs):  # type: ignore[no-untyped-def]
        if written:
            raise OSError(28, "No space left on device")
        written.append(ref)
        real(root, ref, data, **kwargs)

    monkeypatch.setattr(_redaction_limit, "replace_capsule_file", _second_fails)
    res = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    assert res.status_code == 500, res.text
    detail = res.json()["detail"]
    assert "may be partly redacted" in detail
    assert "no new redaction proof" in detail
    assert not (run / "redaction-proof.json").exists()
    assert any(
        e["action"] == "redact" and e.get("result") == "error" for e in audit.read_recent(5)
    )


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="file permissions do not bind"
)
def test_a_folder_that_cannot_be_read_is_answered_409(run: Path) -> None:
    folder = run / "outputs" / "private"
    folder.mkdir()
    (folder / "kept.txt").write_text(f"key {SECRET}\n")
    client = _client(run)
    before = _snapshot(run)
    folder.chmod(0o000)
    try:
        res = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    finally:
        folder.chmod(0o700)
    assert res.status_code == 409, res.text
    assert "cannot be read" in res.json()["detail"]
    assert _snapshot(run) == before


def test_a_proof_written_during_the_scan_is_kept(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(run)
    written = json.dumps({"findings": [], "unsafe_skips": [{"finding_id": "f"}]})
    real = secrets.SecretScannerV0._scan_artifact

    def _scan(self, path, ref, kind):  # type: ignore[no-untyped-def]
        (run / "redaction-proof.json").write_text(written)
        return real(self, path, ref, kind)

    monkeypatch.setattr(secrets.SecretScannerV0, "_scan_artifact", _scan)
    res = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    assert res.status_code == 409, res.text
    assert (run / "redaction-proof.json").read_text() == written
    assert SECRET in (run / "outputs" / "a.txt").read_text()
