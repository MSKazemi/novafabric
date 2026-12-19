"""By default no export adds a file to a sealed capsule.

``nova verify --strict`` and the commands that sign refuse a file the seal does
not cover, so writing an export into a sealed capsule made it fail those checks.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.serve.app import create_app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()

#: command -> the file it writes into the capsule when no --output is named.
EXPORTS: dict[str, tuple[list[str], str]] = {
    "export-aibom": (["export-aibom"], "aibom.json"),
    "export-hipaa-proof": (["export-hipaa-proof"], "hipaa-proof.json"),
    "export-c2pa": (["export-c2pa"], "c2pa-manifest.json"),
    "export-system-card": (["export-system-card"], "system-card.intoto.json"),
    "prov-json": (["lineage", "export-prov"], "prov.json"),
    "prov-n": (["lineage", "export-prov", "--format", "prov-n"], "prov.provn"),
    "energy-attest": (["energy", "attest"], "energy-receipts.jsonl"),
}

_MODEL_CALL = """
import os, pathlib
capsule = pathlib.Path(os.environ["NOVAFABRIC_CAPSULE_DIR"])
with (capsule / "model-calls.jsonl").open("a") as calls:
    calls.write('{"model_call_id": "m1", "started_at": "2026-01-01T00:00:00Z", '
                '"finished_at": "2026-01-01T00:00:01Z"}\\n')
"""


def _capture(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orch.run(command=[sys.executable, "-c", _MODEL_CALL]).capsule_dir


def _files(capsule: Path) -> list[str]:
    return sorted(str(p.relative_to(capsule)) for p in capsule.rglob("*") if p.is_file())


def _strict(capsule: Path) -> int:
    return runner.invoke(app, ["verify", "--strict", str(capsule)]).exit_code


def _said(output: str) -> str:
    return " ".join(output.replace("│", " ").split())


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", EXPORTS)
def test_the_default_output_is_refused_in_a_sealed_capsule(name: str, tmp_path: Path) -> None:
    command, written = EXPORTS[name]
    capsule = _capture(tmp_path)
    assert (capsule / ".seal").is_dir() and _strict(capsule) == 0
    before = _files(capsule)

    result = runner.invoke(app, [*command, str(capsule)], terminal_width=400)

    said = _said(result.output)
    assert result.exit_code == 2, result.output
    assert "is sealed" in said and "Nothing was written" in said, result.output
    assert "--output" in said, result.output
    assert written not in before and _files(capsule) == before
    assert _strict(capsule) == 0


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", EXPORTS)
def test_an_output_outside_a_sealed_capsule_is_written(name: str, tmp_path: Path) -> None:
    command, _ = EXPORTS[name]
    capsule = _capture(tmp_path)
    before = _files(capsule)
    outside = tmp_path / "out.file"

    result = runner.invoke(app, [*command, str(capsule), "--output", str(outside)])

    assert result.exit_code == 0, result.output
    assert outside.stat().st_size > 0 and _files(capsule) == before
    assert _strict(capsule) == 0


@pytest.mark.parametrize("name", EXPORTS)
def test_an_unsealed_capsule_gets_the_default_file(name: str, tmp_path: Path) -> None:
    command, written = EXPORTS[name]
    capsule = _capture(tmp_path)
    assert not (capsule / ".seal").exists()

    result = runner.invoke(app, [*command, str(capsule)])

    assert result.exit_code == 0, result.output
    assert (capsule / written).is_file()


@pytest.mark.usefixtures("sealing")
def test_aibom_generate_refuses_a_sealed_capsule(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _files(capsule)

    for extra in ([], ["--force"]):
        result = runner.invoke(
            app, ["aibom", "generate", str(capsule), *extra], terminal_width=400
        )

        said = _said(result.output)
        assert result.exit_code == 2, result.output
        assert "is sealed" in said and "Nothing was written" in said, result.output
        assert "export-aibom" in said, result.output
    assert _files(capsule) == before and _strict(capsule) == 0


def test_aibom_generate_all_writes_only_the_unsealed_capsules(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    unsealed = _capture(tmp_path)
    request.getfixturevalue("sealing")
    sealed = _capture(tmp_path)
    before = _files(sealed)

    result = runner.invoke(
        app,
        ["aibom", "generate", "--all", "--capsules-dir", str(tmp_path / "runs")],
        terminal_width=400,
    )

    said = _said(result.output)
    assert result.exit_code == 1, result.output
    assert "1 written" in said and "1 sealed" in said, result.output
    assert sealed.name in said and "export-aibom" in said, result.output
    assert (unsealed / "aibom.json").is_file()
    assert _files(sealed) == before and _strict(sealed) == 0


@pytest.mark.usefixtures("sealing")
def test_the_dashboard_route_adds_nothing_to_a_sealed_capsule(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _files(capsule)
    server = create_app(
        token="t", capsule_dir=capsule.parent, db_path=tmp_path / "r.db", static_dir=None
    )
    client = TestClient(server, base_url="http://127.0.0.1", raise_server_exceptions=False)
    headers = {"Authorization": "Bearer t"}

    one = client.post("/api/aibom/generate", headers=headers, json={"run_id": capsule.name})
    every = client.post("/api/aibom/generate", headers=headers, json={"all": True})

    assert one.status_code == 409, one.text
    assert "is sealed" in one.json()["detail"]
    result = every.json()
    assert (result["ok"], result["written"], result["failed"]) == (False, 0, 1), every.text
    assert "is sealed" in result["errors"][0]
    assert _files(capsule) == before and _strict(capsule) == 0
