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

"""An I/O failure in the submission core is a ``CapsuleUnusableError``.

``submit_request`` caught only ``ValueError`` from ``read_scores`` and
``CapsuleEntryError`` from ``capsule_known_digests``, and nothing but the lock
and strict-append errors from ``append_score``. A ``PermissionError`` or a full
disk escaped as a bare ``OSError``: a traceback in the CLI and a 500 with no
audit "error" entry on both servers. The message names the file, never the
capsule's absolute path (it reaches API responses and the audit log).
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

import novafabric.eval.score_submission as score_submission
from novafabric.eval import score_store
from novafabric.eval.score_submission import (
    CapsuleUnusableError,
    ScoresStreamBusyError,
    SubjectNotFoundError,
    submit,
)
from novafabric.eval.scores import SCORES_FILENAME, read_scores

_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_CARD = "sha256:" + "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"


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


def _submit(capsule: Path, tmp_path: Path, subject: str = _SPAN) -> object:
    return submit(
        capsule,
        name="answer_correct",
        value=0.5,
        value_type="numeric",
        evaluator_id="ci://acme/repo#judge@v3",
        subject=subject,
        eval_card_digest=_CARD,
        db_path=tmp_path / "registry.db",
    )


def _denied(path: Path) -> PermissionError:
    return PermissionError(errno.EACCES, "Permission denied", str(path))


def test_success_still_appends(capsule: Path, tmp_path: Path) -> None:
    _submit(capsule, tmp_path)
    assert len(read_scores(capsule / SCORES_FILENAME)) == 1


def test_unreadable_scores_log_is_unusable(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _read(*_args: object, **_kwargs: object) -> object:
        raise _denied(capsule / SCORES_FILENAME)

    monkeypatch.setattr(score_submission, "capsule_scores", _read)
    with pytest.raises(CapsuleUnusableError) as info:
        _submit(capsule, tmp_path)
    message = str(info.value)
    assert message.startswith(f"{SCORES_FILENAME}: cannot be read: Permission denied")
    assert str(tmp_path) not in message
    assert not isinstance(info.value, ScoresStreamBusyError)


def test_unreadable_capsule_file_is_unusable(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _read(*_args: object, **_kwargs: object) -> bytes:
        raise _denied(capsule / "capsule.yaml")

    monkeypatch.setattr(score_submission, "read_capsule_file", _read)
    with pytest.raises(CapsuleUnusableError) as info:
        _submit(capsule, tmp_path)
    message = str(info.value)
    assert message.startswith("capsule.yaml: cannot be read to check the subject")
    assert str(tmp_path) not in message
    assert not (capsule / SCORES_FILENAME).exists()


def test_full_disk_on_append_is_unusable(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _append(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device", str(capsule / SCORES_FILENAME))

    monkeypatch.setattr(score_store, "append_score", _append)
    with pytest.raises(CapsuleUnusableError) as info:
        _submit(capsule, tmp_path)
    message = str(info.value)
    assert "No space left on device" in message
    assert "the score was not recorded" in message
    assert str(tmp_path) not in message


def test_oserror_without_a_filename_names_the_fallback(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Edge: no filename, no strerror -- the message still says something true."""

    def _append(*_args: object, **_kwargs: object) -> None:
        raise OSError("boom")

    monkeypatch.setattr(score_store, "append_score", _append)
    with pytest.raises(CapsuleUnusableError, match=rf"^{SCORES_FILENAME}: the append failed: "):
        _submit(capsule, tmp_path)


def test_subject_rejection_is_unchanged(capsule: Path, tmp_path: Path) -> None:
    with pytest.raises(SubjectNotFoundError):
        _submit(capsule, tmp_path, subject="sha256:" + "ab" * 32)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads a mode-000 file, so the permission check cannot fail",
)
def test_real_mode_000_scores_log_is_unusable(capsule: Path, tmp_path: Path) -> None:
    log = capsule / SCORES_FILENAME
    log.write_text("")
    log.chmod(0)
    try:
        with pytest.raises(CapsuleUnusableError) as info:
            _submit(capsule, tmp_path)
    finally:
        log.chmod(0o600)
    assert str(tmp_path) not in str(info.value)
    assert log.read_text() == ""
