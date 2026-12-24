"""OTLP traces from a real TypeScript agent: Vercel AI SDK 7.1.18 on Node 24.

The fixtures are the bytes that agent's OpenTelemetry exporter posted, pointed at the
ingest URL by ``@novafabric/sdk``'s ``otlpTraceEndpoint()``. ``generate.mjs`` beside them
says how to make them again. What actually happened (model requests, tool bodies that
ran, what the caller got) was counted by that script, not by the telemetry, and is in
``ledger.json``. No test here needs Node. Tests named ``test_limit_*`` pin what the
capsule does not show.
"""

from __future__ import annotations

import hashlib
import json
import re
import socket
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    write_ingest_capsule_finalized,
)
from novafabric.serve.app import create_app
from otel.test_ingest_seal_roundtrip import _verify_offline, seal_config  # noqa: F401

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp" / "vercel-ai-sdk-7.1.18"
GUIDE = Path(__file__).parents[2] / "docs" / "integrations" / "typescript-ai-sdk.md"
LEDGER: dict[str, Any] = json.loads((FIXTURES / "ledger.json").read_text())["scenarios"]
#: The scenarios exported with the AI SDK's GenAI-convention telemetry.
GENAI = ["tool-turn", "tool-error", "cut-stream", "inputs-off"]
CONTENT_MARKERS = [
    f"CANARY-{name}"
    for name in ("SYSTEM", "PROMPT", "ARG", "RESULT", "ANSWER", "ERROR", "PARTIAL")
]


@pytest.fixture(autouse=True)
def default_capture_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


def _export(name: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return payload


def _capsule(name: str, root: Path) -> tuple[Path, GenAIIngestResult]:
    result = ingest_otlp_json(_export(name))
    capsule, finalized = write_ingest_capsule_finalized(result, root / "runs")
    assert finalized.sealed, finalized.unsealed_reason
    return capsule, result


def _stored(directory: Path) -> str:
    return "".join(
        p.read_bytes().decode(errors="replace") for p in directory.rglob("*") if p.is_file()
    )


def test_the_fixture_files_are_the_ones_the_generator_wrote() -> None:
    manifest = json.loads((FIXTURES / "MANIFEST.json").read_text())
    for name, digest in manifest["sha256"].items():
        assert digest == "sha256:" + hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest()
    assert {s["file"] for s in LEDGER.values()} | {"ledger.json"} == set(manifest["sha256"])
    assert manifest["direct"]["ai"] == "7.1.18"


def test_the_guide_states_the_recorded_versions_and_times() -> None:
    manifest = json.loads((FIXTURES / "MANIFEST.json").read_text())
    guide = " ".join(GUIDE.read_text().split())
    assert f"| Node | {manifest['node']} |" in guide
    for package, version in manifest["direct"].items():
        if package != "zod":  # the agent's own schema library, not part of the path
            assert re.search(rf"\| `{re.escape(package)}`[^|]*\| {re.escape(version)}\b", guide), package
    times = manifest["wall_clock_ms"]
    assert (
        f"a median of {times['telemetry_off_median']:.2f} ms with telemetry off and "
        f"{times['telemetry_on_and_flushed_median']:.2f} ms with telemetry on"
    ) in guide
    assert f"over {times['pairs']} pairs" in guide


@pytest.mark.parametrize("name", GENAI)
def test_recorded_calls_match_what_actually_ran(name: str) -> None:
    result = ingest_otlp_json(_export(name))

    assert len(result.model_calls) == LEDGER[name]["model_requests"]
    assert len(result.tool_calls) == LEDGER[name]["tool_bodies_run"]
    assert all(c["tool_name"] == "lookup_order" for c in result.tool_calls)
    assert all(c["gen_ai.request.model"] == "stub-model" for c in result.model_calls)


@pytest.mark.parametrize(
    ("name", "run", "reasons", "models", "tools"),
    [
        ("tool-turn", "success", None, ["success", "success"], ["success"]),
        ("tool-error", "partial", "span_error", ["success", "success"], ["error"]),
        ("cut-stream", "partial", "span_error", ["error"], []),
        ("inputs-off", "success", None, ["success", "success"], ["success"]),
    ],
)
def test_the_sealed_capsule_states_the_outcome_and_verifies_offline(
    name: str,
    run: str,
    reasons: str | None,
    models: list[str],
    tools: list[str],
    tmp_path: Path,
    seal_config: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capsule, result = _capsule(name, tmp_path)

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["capture_mode"] == "otel-import"
    assert manifest["metadata"]["capture_level"] == "ingested-otlp"
    assert manifest["status"] == run
    recorded = manifest["metadata"].get("otlp.status_reasons")
    assert (recorded is None) if reasons is None else (reasons in str(recorded))
    assert [c["status"] for c in result.model_calls] == models
    assert [c["status"] for c in result.tool_calls] == tools
    code, report = _verify_offline(capsule, tmp_path, monkeypatch)
    assert (code, report["valid"], report["capsule_binding_ok"]) == (0, True, True), report


def test_a_failed_tool_rewritten_as_success_fails_verification(
    tmp_path: Path, seal_config: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    capsule, _ = _capsule("tool-error", tmp_path)
    path = capsule / "tool-calls.jsonl"
    original = path.read_text()
    assert original.count('"status":"error"') == 1
    path.write_text(original.replace('"status":"error"', '"status":"success"'))

    code, report = _verify_offline(capsule, tmp_path, monkeypatch)

    assert (code, report["valid"], report["capsule_binding_ok"]) == (1, False, False), report


def test_the_evidence_bundle_verifies_offline_and_a_tampered_one_does_not(
    tmp_path: Path, seal_config: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    capsule, _ = _capsule("tool-error", tmp_path)
    private, public = generate_keypair(tmp_path / "keys")
    bundle = EvidenceBundleBuilder(capsule, LocalSigner(private), tmp_path / "run.zip").build()
    with zipfile.ZipFile(bundle) as archive:
        members = {i.filename: archive.read(i) for i in archive.infolist()}
    target = next(n for n in members if n.endswith("tool-calls.jsonl"))
    assert b'"status":"error"' in members[target]
    members[target] = members[target].replace(b'"status":"error"', b'"status":"success"')
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(tampered, "w") as archive:
        for filename, data in members.items():
            archive.writestr(filename, data)

    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "auditor-home"))

    def _no_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("verification tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    verify = ["verify", "--public-key", str(public)]
    good = CliRunner().invoke(app, [*verify, str(bundle)])
    bad = CliRunner().invoke(app, [*verify, str(tampered)])

    assert good.exit_code == 0, good.output
    assert bad.exit_code == 1, bad.output


def test_no_content_reaches_the_capsule_at_the_default_level(
    tmp_path: Path, seal_config: Path  # noqa: F811
) -> None:
    for name in [*GENAI, "legacy-telemetry"]:
        capsule, _ = _capsule(name, tmp_path / name)
        stored = _stored(capsule)
        assert "stub-model" in stored  # the capsule was written and read
        for marker in CONTENT_MARKERS:
            assert marker not in stored, f"{name}: {marker}"
    # The check above is not vacuous: the exporter did send the content.
    sent = "".join((FIXTURES / f"{n}.json").read_text() for n in ("tool-turn", "tool-error"))
    for marker in CONTENT_MARKERS[:-1]:
        assert marker in sent, marker


@pytest.mark.parametrize("level", [None, "forensic"])
def test_a_key_in_the_agents_content_is_not_stored_even_when_content_is(
    level: str | None,
    tmp_path: Path,
    seal_config: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``forensic`` keeps prompts and tool results; a key inside them is still redacted."""
    if level:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    key = "sk-" + "FxNotARealKey0000000000000"  # two pieces: no scanner reads it as real
    export = (FIXTURES / "tool-turn.json").read_text()
    for marker in ("CANARY-PROMPT", "CANARY-RESULT"):
        assert marker in export
        export = export.replace(marker, key)
    capsule, finalized = write_ingest_capsule_finalized(
        ingest_otlp_json(json.loads(export)), tmp_path / "runs"
    )

    stored = _stored(capsule)
    assert finalized.sealed, finalized.unsealed_reason
    assert key not in stored
    # Not vacuous: at ``forensic`` the text around the key and the answer are there.
    kept = level == "forensic"
    assert ("Where is my order?" in stored, "CANARY-ANSWER" in stored) == (kept, kept)


def test_recording_off_in_the_sdk_sends_no_content() -> None:
    """The source-side control: ``recordInputs``/``recordOutputs`` false."""
    exported = (FIXTURES / "inputs-off.json").read_text()

    assert "CANARY" not in exported and "lookup_order" in exported


def test_limit_the_partial_answer_of_a_cut_stream_is_not_exported() -> None:
    """The caller received text before the failure; the capsule cannot show it."""
    assert LEDGER["cut-stream"]["caller_saw"] == "stream error"
    assert "CANARY-PARTIAL" not in (FIXTURES / "cut-stream.json").read_text()
    call = ingest_otlp_json(_export("cut-stream")).model_calls[0]
    assert "gen_ai.usage.output_tokens" not in call
    assert "gen_ai.response.finish_reasons" not in call


def test_limit_the_legacy_telemetry_records_no_tool_call_and_marks_the_run_partial(
    tmp_path: Path, seal_config: Path  # noqa: F811
) -> None:
    """``LegacyOpenTelemetry`` names tools ``ai.toolCall.*``, which ingest does not map."""
    assert LEDGER["legacy-telemetry"]["tool_bodies_run"] == 1

    capsule, result = _capsule("legacy-telemetry", tmp_path)

    assert (len(result.model_calls), len(result.tool_calls)) == (2, 0)
    assert result.skipped_spans == 2
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["status"] == "partial"
    assert "tool_call_not_recorded" in str(manifest["metadata"]["otlp.status_reasons"])
    assert int(manifest["metadata"]["otlp.spans_skipped"]) == 2


def test_the_ingest_route_takes_the_exporters_body(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    client = TestClient(create_app(token="t", capsule_dir=runs))

    response = client.post(
        "/api/otlp/v1/traces",
        content=(FIXTURES / "tool-turn.json").read_bytes(),
        headers={
            "Authorization": "Bearer t",
            "Content-Type": "application/json",
            "Host": "127.0.0.1:4321",
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["content"] == "digest"
    assert len(list(runs.glob("*/capsule.yaml"))) == 1
