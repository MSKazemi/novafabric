"""``nova comment add`` adds nothing to a sealed capsule.

Its ``comments.jsonl`` is a file the seal does not cover, which strict
verification refuses.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()


def _capture(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir


def _files(capsule: Path) -> list[str]:
    return sorted(p.relative_to(capsule).as_posix() for p in capsule.rglob("*"))


def _strict(capsule: Path) -> int:
    return runner.invoke(app, ["verify", "--strict", str(capsule)]).exit_code


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize(
    "subject",
    [["--subject", "{capsule}"], ["--subject", "sha256:" + "0" * 64, "--capsule", "{capsule}"]],
    ids=["directory", "digest"],
)
def test_comment_add_refuses_a_sealed_capsule(subject: list[str], tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _files(capsule)
    args = ["comment", "add", *[a.format(capsule=capsule) for a in subject], "--body", "note"]

    result = runner.invoke(app, args, terminal_width=400)

    said = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "is sealed" in said and "Nothing was written" in said, result.output
    assert _files(capsule) == before and _strict(capsule) == 0


def test_comment_add_writes_to_an_unsealed_capsule(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    result = runner.invoke(
        app, ["comment", "add", "--subject", str(capsule), "--body", "note"]
    )

    assert result.exit_code == 0, result.output
    assert (capsule / "comments.jsonl").is_file()
