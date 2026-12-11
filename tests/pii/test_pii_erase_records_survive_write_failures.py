"""`nova pii erase` keeps both records of an erasure when one of them cannot be written.

Bug: the DEK was destroyed first, then ``--output`` was written, then the
``erasure.request`` audit event was appended. An ``--output`` that could not be
written (an existing directory, a read-only location) raised a traceback after
the DEK was gone: no receipt anywhere and no audit event, for an erasure that
cannot be undone. An audit append that failed raised a traceback too, before the
receipt reached stdout. The server route already caught the audit failure; the
CLI did not.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.pii.dek import DEKStore

runner = CliRunner()
SUBJECT = "dana@example.com"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    cwd = tmp_path / "cwd"  # legacy ./.novafabric hold stores are read from the cwd
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    store = DEKStore(h / "dek.db")
    store.get_or_create_dek(SUBJECT)
    store.close()
    return h


def _dek_exists(home: Path) -> bool:
    store = DEKStore(home / "dek.db")
    try:
        return store.get_dek(SUBJECT) is not None
    finally:
        store.close()


def _erasure_events() -> list[dict[str, Any]]:
    path = Path(os.environ["NOVAFABRIC_AUDIT_LOG_PATH"])
    if not path.exists():
        return []
    events = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [e for e in events if e.get("event_type") == "erasure.request"]


def test_an_unwritable_output_still_yields_the_receipt_and_the_audit_event(
    home: Path, tmp_path: Path
) -> None:
    target = tmp_path / "receipt-is-a-directory"
    target.mkdir()

    result = runner.invoke(
        app, ["pii", "erase", SUBJECT, "--retention-months", "0", "--output", str(target)]
    )

    # A clean exit 1, not a traceback (CliRunner reports a crash as exit 1 too).
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert not _dek_exists(home), "the erasure itself is expected to have happened"
    receipt = json.loads(result.stdout)
    assert receipt["subject_id"] == SUBJECT
    assert "could not be written" in result.stderr
    assert str(target) in result.stderr.replace("\n", "")
    events = _erasure_events()
    assert len(events) == 1
    assert events[0]["details"]["state"] == "COMPLETED"


def test_a_failed_audit_append_still_emits_the_receipt_and_exits_1(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("audit log is read-only")

    monkeypatch.setattr("novafabric.cli.pii_erase.audit_erasure", _boom)

    result = runner.invoke(app, ["pii", "erase", SUBJECT, "--retention-months", "0"])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert not _dek_exists(home)
    assert json.loads(result.stdout)["subject_id"] == SUBJECT
    stderr = result.stderr.replace("\n", " ")
    assert "audit event could not be appended" in stderr
    assert "audit log is read-only" in stderr


def test_a_writable_output_is_unchanged_exit_0_and_nothing_on_stdout(
    home: Path, tmp_path: Path
) -> None:
    out = tmp_path / "nested" / "receipt.json"

    result = runner.invoke(
        app, ["pii", "erase", SUBJECT, "--retention-months", "0", "--output", str(out)]
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == ""
    assert json.loads(out.read_text(encoding="utf-8"))["subject_id"] == SUBJECT
    assert not _dek_exists(home)
    assert len(_erasure_events()) == 1


def test_a_missing_subject_still_fails_before_anything_is_recorded(
    home: Path, tmp_path: Path
) -> None:
    out = tmp_path / "receipt.json"

    result = runner.invoke(
        app, ["pii", "erase", "nobody@example.com", "--retention-months", "0", "-o", str(out)]
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert not out.exists()
    assert _erasure_events() == []
    assert _dek_exists(home), "another subject's DEK must be untouched"
