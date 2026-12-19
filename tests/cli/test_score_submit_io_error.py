# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""``nova score submit`` answers an I/O failure with the structured error line.

An unreadable ``scores.jsonl`` or ``capsule.yaml`` raised ``PermissionError``
straight out of the validation core, and a locked or corrupt registry DB raised
``sqlite3.OperationalError``; both ended in a traceback instead of the documented
``{"error": ..., "message": ...}`` line on stderr.
"""

from __future__ import annotations

import errno
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import novafabric.cli.score as score_cli
import novafabric.eval.score_submission as score_submission
from novafabric.cli.main import app
from novafabric.eval import score_store
from novafabric.eval.scores import SCORES_FILENAME

runner = CliRunner()

_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_CARD = "sha256:" + "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"

#: A capsule-file I/O failure: ``io_error`` from the CLI guard, or
#: ``capsule_unusable`` once the submission core wraps the OSError itself.
_CAPSULE_IO_CODES = ("io_error", "capsule_unusable")


@pytest.fixture(autouse=True)
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nfhome"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    (cap / "trace.jsonl").write_text(
        json.dumps({"span_id": "root", "span_digest": _SPAN}) + "\n"
    )
    return cap


def _invoke(capsule: Path) -> Any:
    return runner.invoke(
        app,
        [
            "score", "submit",
            "--capsule", str(capsule),
            "--name", "answer_correct",
            "--value", "0.87",
            "--evaluator", "ci://acme/repo#judge@v3",
            "--subject", _SPAN,
            "--eval-card", _CARD,
        ],
    )


def _assert_io_error(result: Any, codes: tuple[str, ...] = ("io_error",)) -> dict[str, Any]:
    # A clean exit, not a traceback: CliRunner reports both as a non-zero code.
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    error = json.loads(result.stderr.strip())
    assert error["error"] in codes
    assert error["message"]
    assert "Traceback" not in result.output
    return error


def test_submit_still_succeeds(capsule: Path) -> None:
    result = _invoke(capsule)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.strip())["name"] == "answer_correct"


def test_permission_error_is_a_structured_error(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _denied(*_args: object, **_kwargs: object) -> object:
        raise PermissionError(errno.EACCES, "Permission denied", str(capsule / SCORES_FILENAME))

    monkeypatch.setattr(score_cli, "submit", _denied)
    error = _assert_io_error(_invoke(capsule))
    assert "Permission denied" in error["message"]


def test_registry_db_error_is_a_structured_error(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _locked(*_args: object, **_kwargs: object) -> object:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(score_submission, "find_config_for_score", _locked)
    error = _assert_io_error(_invoke(capsule))
    assert "database is locked" in error["message"]
    assert not (capsule / SCORES_FILENAME).exists()


def test_full_disk_on_append_is_a_structured_error(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(score_store, "append_score", _full)
    # The submission core may report it as an unusable capsule; both exit 2.
    _assert_io_error(_invoke(capsule), _CAPSULE_IO_CODES)
    assert not (capsule / SCORES_FILENAME).exists()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads a mode-000 file, so the permission check cannot fail",
)
def test_unreadable_scores_log_is_a_structured_error(capsule: Path) -> None:
    log = capsule / SCORES_FILENAME
    log.write_text("")
    log.chmod(0)
    try:
        _assert_io_error(_invoke(capsule), _CAPSULE_IO_CODES)
    finally:
        log.chmod(0o600)
    assert log.read_text() == ""


def test_rejection_codes_are_unchanged(capsule: Path) -> None:
    """Edge: an ordinary rejection keeps its own code and exit 1."""
    result = runner.invoke(
        app,
        [
            "score", "submit", "--capsule", str(capsule),
            "--name", "answer_correct", "--value", "0.5",
            "--evaluator", "ci://acme/repo#judge@v3",
            "--subject", "sha256:" + "ab" * 32, "--eval-card", _CARD,
        ],
    )
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert json.loads(result.stderr.strip())["error"] == "subject_not_found"
