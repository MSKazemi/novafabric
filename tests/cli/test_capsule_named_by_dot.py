"""A capsule given as "." or "..": its name and parent are still its own."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli._capsule_ref import resolve_capsule_ref
from novafabric.cli.main import app

RUN = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / RUN
    (cap / "sub").mkdir(parents=True)
    (cap / "capsule.yaml").write_text(
        f"schema_version: '0.1'\nrun_id: {RUN}\nstatus: success\n"
        "created_at: '2026-01-01T00:00:00Z'\n"
    )
    (cap / "redaction-proof.json").write_text(json.dumps({"findings": []}))
    return cap


@pytest.mark.parametrize(("cwd", "ref"), [(".", "."), ("sub", "..")], ids=["dot", "dotdot"])
def test_the_default_crate_goes_beside_the_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd: str, ref: str
) -> None:
    cap = _capsule(tmp_path)
    monkeypatch.chdir(cap / cwd)

    result = CliRunner().invoke(app, ["export-rocrate", ref])

    assert result.exit_code == 0, result.output
    assert (tmp_path / f"{RUN}.rocrate.zip").is_file()
    assert not list(cap.rglob("*.zip"))


@pytest.mark.parametrize(("cwd", "ref"), [(".", "."), ("sub", "..")], ids=["dot", "dotdot"])
def test_a_resolved_reference_keeps_the_capsule_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd: str, ref: str
) -> None:
    cap = _capsule(tmp_path)
    monkeypatch.chdir(cap / cwd)

    assert resolve_capsule_ref(ref).name == RUN
