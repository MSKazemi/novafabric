"""Bounds on an untrusted Inspect log, JSON or ``.eval``."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from eval.test_inspect_eval_log import _members, _write
from novafabric.eval import inspect_interop
from novafabric.eval.inspect_eval_log import EVAL_LEDGER_PATH, import_eval_archive
from novafabric.eval.inspect_interop import (
    InspectLogError,
    import_inspect_data,
    import_inspect_log,
)


def _log(path: Path, **extra: object) -> Path:
    path.write_text(json.dumps({"version": 2, "eval": {"task": "t"}, **extra}))
    return path


def test_a_json_log_within_bounds_is_read(tmp_path: Path) -> None:
    assert import_inspect_log(_log(tmp_path / "log.json")).provenance.task == "t"


def test_an_oversize_json_log_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inspect_interop, "MAX_JSON_LOG_BYTES", 8)
    with pytest.raises(InspectLogError, match="larger than 8 bytes"):
        import_inspect_log(_log(tmp_path / "log.json"))


@pytest.mark.parametrize("depth", [600, 200_000])
def test_a_deeply_nested_json_log_is_refused(tmp_path: Path, depth: int) -> None:
    path = tmp_path / "log.json"
    path.write_text("[" * depth + "]" * depth)
    with pytest.raises(InspectLogError):
        import_inspect_log(path)


def test_a_path_that_is_not_a_regular_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(InspectLogError, match="not a regular file"):
        import_inspect_log(tmp_path)
    if hasattr(os, "mkfifo"):  # opening it would otherwise wait for a writer
        os.mkfifo(tmp_path / "pipe")
        with pytest.raises(InspectLogError, match="not a regular file"):
            import_inspect_log(tmp_path / "pipe")


def test_a_deeply_nested_eval_member_is_refused(tmp_path: Path) -> None:
    members = _members()
    members["header.json"] = b"[" * 600 + b"]" * 600
    with pytest.raises(InspectLogError, match="nested more than"):
        import_eval_archive(_write(tmp_path / "log.eval", members), tmp_path / "capsule")
    assert not (tmp_path / "capsule").exists()


def test_a_scores_block_that_is_not_an_object_is_named_not_copied(tmp_path: Path) -> None:
    result = import_inspect_data(
        {"version": 2, "eval": {}, "samples": [{"id": 1, "scores": ["private text"]}]}, "log"
    )
    assert result.omitted == ["samples[0].scores"]
    assert "private text" not in result.model_dump_json()

    members = _members()
    sample = json.loads(members["samples/q1_epoch_1.json"])
    sample["scores"] = ["private text"]
    members["samples/q1_epoch_1.json"] = json.dumps(sample).encode()
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", members), capsule)
    ledger = (capsule / EVAL_LEDGER_PATH).read_text()
    assert "samples[0].scores" in ledger
    assert "private text" not in ledger
