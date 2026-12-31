"""examples/runai-reference: one captured synthetic agent, bound to synthetic Run:ai exports.

Runs the real ``nova capture`` CLI. The expected counts come from the loopback
model server and from the tool body, never from the capsule under test.
"""

from __future__ import annotations

import importlib.util
import json
import platform
import shutil
import zipfile
from importlib import metadata
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.runai import derive_runai_evidence, verify_runai_evidence
from novafabric.evidence.signing import LocalSigner, generate_keypair

pytest.importorskip("openai")

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-runai-reference")

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / "tests" / "fixtures" / "runai"
SCOPE = {
    "source_version": "3.0",
    "cluster_id": "c1111111-1111-4111-8111-111111111111",
    "project_id": "4001",
    "workload_id": "a1111111-1111-4111-8111-111111111111",
    "audit_entity_type": "workload",
}


def _load() -> ModuleType:
    path = REPO / "examples" / "runai-reference" / "run.py"
    spec = importlib.util.spec_from_file_location("runai_reference_run", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def lab() -> ModuleType:
    return _load()


@pytest.fixture(scope="module")
def two_runs(lab: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    """The same workload run twice, as a restart or retry would."""
    out = tmp_path_factory.mktemp("runai")
    return [lab.run(out / "first"), lab.run(out / "second")]


def _derive(tmp_path: Path, capsule: Path, **scope: str) -> tuple[dict[str, Any], LocalSigner]:
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    envelope = derive_runai_evidence(
        FIXTURES / "workloads.json",
        FIXTURES / "audit.json",
        signer=signer,
        capsule_dir=capsule,
        **{**SCOPE, **scope},
    )
    return envelope, signer


def _verify(
    envelope: dict[str, Any], signer: LocalSigner, **kwargs: Path
) -> tuple[str, list[str]]:
    result = verify_runai_evidence(
        envelope,
        trusted_public_key_pem=signer.public_pem,
        workload_export=FIXTURES / "workloads.json",
        audit_export=FIXTURES / "audit.json",
        **kwargs,
    )
    return result.status, result.reasons


def test_one_model_call_and_one_tool_call_match_the_witnesses(
    two_runs: list[dict[str, Any]],
) -> None:
    for report in two_runs:
        assert report["capture"] == {
            "model_calls": {"witnessed": 1, "recorded": 1, "state": "match"},
            "tool_calls": {"witnessed": 1, "recorded": 1, "state": "match"},
        }
        assert report["statement"] == {"status": "PASS", "reasons": []}


def test_the_report_names_the_versions_it_ran_with(two_runs: list[dict[str, Any]]) -> None:
    """A recorded run says nothing about another version, so each report states its own."""
    assert two_runs[0]["versions"] == {
        "python": platform.python_version(),
        "novafabric": metadata.version("novafabric"),
        "openai": metadata.version("openai"),
    }


def test_the_report_names_what_was_not_run(two_runs: list[dict[str, Any]]) -> None:
    assert set(two_runs[0]["not_run"]) >= {
        "runai_cluster",
        "openshift",
        "gpu_metrics",
        "scale",
        "workload_pod_uid_link",
    }


def test_each_run_has_its_own_capsule_and_statements_do_not_cross(
    two_runs: list[dict[str, Any]], tmp_path: Path
) -> None:
    first, second = (Path(r["capsule"]) for r in two_runs)
    assert two_runs[0]["run_id"] != two_runs[1]["run_id"]

    envelope, signer = _derive(tmp_path, first)

    assert _verify(envelope, signer, capsule_dir=first) == ("PASS", [])
    assert _verify(envelope, signer, capsule_dir=second) == ("INVALID", ["capsule_mismatch"])


def test_the_derived_bundle_verifies_and_a_tampered_one_does_not(
    two_runs: list[dict[str, Any]], tmp_path: Path
) -> None:
    report = two_runs[0]
    envelope = json.loads(Path(report["statement_file"]).read_text(encoding="utf-8"))
    signer_pem = Path(report["public_key"]).read_bytes()

    def verify(bundle: Path) -> str:
        return verify_runai_evidence(
            envelope,
            trusted_public_key_pem=signer_pem,
            workload_export=FIXTURES / "workloads.json",
            audit_export=FIXTURES / "audit.json",
            bundle=bundle,
        ).status

    pristine = Path(report["bundle"])
    assert verify(pristine) == "PASS"

    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(pristine) as src, zipfile.ZipFile(tampered, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "run-capsule/tool-calls.jsonl":
                data += b"{}\n"
            dst.writestr(name, data)
    assert verify(tampered) == "INVALID"


@pytest.mark.parametrize("stream", ["model-calls.jsonl", "tool-calls.jsonl"])
def test_a_lost_agent_event_is_not_reported_as_complete(
    lab: ModuleType, two_runs: list[dict[str, Any]], tmp_path: Path, stream: str
) -> None:
    original = Path(two_runs[0]["capsule"])
    capsule = tmp_path / "capsule"
    shutil.copytree(original, capsule)
    (capsule / stream).write_text("")
    envelope, signer = _derive(tmp_path, original)

    checked = lab.check_capture(capsule, model_calls=1, tool_calls=1)

    assert checked[stream.replace("-", "_").removesuffix(".jsonl")]["state"] == "mismatch"
    assert _verify(envelope, signer, capsule_dir=capsule)[0] == "INVALID"


def test_an_unwitnessed_run_is_unknown(lab: ModuleType, tmp_path: Path) -> None:
    checked = lab.check_capture(tmp_path, model_calls=0, tool_calls=0)

    assert {entry["state"] for entry in checked.values()} == {"unknown"}


@pytest.mark.parametrize(
    "scope",
    [
        {"workload_id": "a9999999-9999-4999-8999-999999999999"},
        # Same workload name, another cluster.
        {"workload_id": "a2222222-2222-4222-8222-222222222222"},
    ],
)
def test_a_wrong_workload_is_not_linked(
    two_runs: list[dict[str, Any]], tmp_path: Path, scope: dict[str, str]
) -> None:
    capsule = Path(two_runs[0]["capsule"])

    envelope, signer = _derive(tmp_path, capsule, **scope)

    status, reasons = _verify(envelope, signer, capsule_dir=capsule)
    assert status == "UNKNOWN"
    assert "workload_not_found" in reasons


def test_two_runs_of_the_workload_show_no_diff(two_runs: list[dict[str, Any]]) -> None:
    result = CliRunner().invoke(app, ["diff", *(r["capsule"] for r in two_runs)])

    assert result.exit_code == 0, result.output
    assert "changed=0  added=0  removed=0" in result.output


def test_the_default_capture_level_leaves_the_tool_call_unreplayable(
    two_runs: list[dict[str, Any]],
) -> None:
    capsule = Path(two_runs[0]["capsule"])
    verdict = json.loads((capsule / "replayability.json").read_text(encoding="utf-8"))

    assert verdict["replayable"] == "partial"
    assert verdict["model_calls"]["servable"] == 1
    assert verdict["tool_calls"]["not_servable"] == 1
