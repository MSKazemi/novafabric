"""OTLP/JSON export -> capsule -> seal -> offline ``nova verify``.

Covers both vocabularies the ingest maps (OTel GenAI and OpenInference), the
tamper cases, and the line the user guide draws between values copied from the
export and values NovaFabric records itself.
"""

from __future__ import annotations

import datetime
import json
import socket
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    write_ingest_capsule_finalized,
)
from novafabric.trust.novaseal.local_identity import init_local_identity

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp"
# The last two are real producer output; see test_nemo_relay_interop.py.
EXPORTS = [
    "genai-traces-valid.json",
    "openinference-traces-valid.json",
    "nemo-relay-0.11.3/otlp-gen_ai.json",
    "nemo-relay-0.11.3/otlp-openinference.json",
]


@pytest.fixture()
def seal_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway local signing profile, with no TSA (so sealing stays offline)."""
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "seal.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OTLP-Seal-Test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    config_path = tmp_path / "novaseal.yaml"
    config_path.write_text(
        f"profile: local\nkey_path: {key_path}\ncert_path: {cert_path}\n"
        f"tsa_url: \nmerkle_db: {tmp_path / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config_path))
    return config_path


def _ingest(name: str, tmp_path: Path) -> tuple[Path, GenAIIngestResult]:
    result = ingest_otlp_json(json.loads((FIXTURES / name).read_text()))
    capsule, finalized = write_ingest_capsule_finalized(result, tmp_path / "runs")
    assert finalized.sealed, finalized.unsealed_reason
    return capsule, result


@pytest.fixture()
def pinned_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Sign with a ``nova seal init`` identity; return the CA the verifier pins."""
    paths = init_local_identity(tmp_path / "signer-home").paths
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(paths.config))
    return paths.ca_cert


def _verify_offline(
    capsule: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *options: str,
) -> tuple[int, dict[str, Any]]:
    """``nova verify`` as a third party: no seal config, no log, no network."""

    def _no_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("verification tried to open a network connection")

    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "auditor-home"))
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    outcome = CliRunner().invoke(app, ["verify", "--json", *options, str(capsule)])
    assert outcome.exception is None or isinstance(outcome.exception, SystemExit)
    return outcome.exit_code, json.loads(outcome.stdout)


@pytest.mark.parametrize("export", EXPORTS)
def test_sealed_ingest_verifies_offline(
    export: str, tmp_path: Path, seal_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, _ = _ingest(export, tmp_path)

    code, report = _verify_offline(capsule, tmp_path, monkeypatch)

    assert code == 0, report
    assert report["valid"] is True
    assert report["capsule_binding_ok"] is True
    # What a pass does not claim: no anchored signer and no trusted time.
    assert report["identity_trust"] == "self-asserted"
    assert report["timestamp_ok"] is None


@pytest.mark.parametrize("export", EXPORTS)
@pytest.mark.parametrize(
    ("target", "old", "new"),
    [
        ("model-calls.jsonl", '"gen_ai.usage.input_tokens":', '"gen_ai.usage.input_tokens":9'),
        ("tool-calls.jsonl", '"tool_name":"', '"tool_name":"x'),
        ("capsule.yaml", "capture_level: ingested-otlp", "capture_level: native"),
    ],
)
def test_tampered_ingest_capsule_fails(
    export: str,
    target: str,
    old: str,
    new: str,
    tmp_path: Path,
    seal_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capsule, _ = _ingest(export, tmp_path)
    path = capsule / target
    original = path.read_text()
    assert old in original
    path.write_text(original.replace(old, new, 1))

    code, report = _verify_offline(capsule, tmp_path, monkeypatch)

    assert code == 1
    assert report["valid"] is False
    assert report["capsule_binding_ok"] is False


def test_verification_against_a_pinned_root_accepts_its_signer(
    tmp_path: Path, pinned_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, _ = _ingest("genai-traces-valid.json", tmp_path)

    code, report = _verify_offline(
        capsule, tmp_path, monkeypatch, "--ca-bundle", str(pinned_root)
    )

    assert code == 0, report
    assert report["identity_trust"] == "local-ca-pinned"


def test_a_pinned_root_rejects_a_tampered_capsule(
    tmp_path: Path, pinned_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, _ = _ingest("genai-traces-valid.json", tmp_path)
    path = capsule / "tool-calls.jsonl"
    path.write_text(path.read_text().replace('"tool_name":"', '"tool_name":"x', 1))

    code, report = _verify_offline(
        capsule, tmp_path, monkeypatch, "--ca-bundle", str(pinned_root)
    )

    assert code == 1
    assert report["valid"] is False


def test_a_pinned_root_rejects_a_capsule_sealed_by_another_signer(
    tmp_path: Path, seal_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-sealing with one's own key passes an unpinned check only."""
    capsule, _ = _ingest("genai-traces-valid.json", tmp_path)
    other_ca = init_local_identity(tmp_path / "other-home").paths.ca_cert

    code, report = _verify_offline(
        capsule, tmp_path, monkeypatch, "--ca-bundle", str(other_ca)
    )

    assert code == 1
    assert report["valid"] is False


def test_rewriting_a_failed_relay_tool_as_success_fails_verification(
    tmp_path: Path, seal_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, _ = _ingest("nemo-relay-0.11.3/otlp-gen_ai.json", tmp_path)
    path = capsule / "tool-calls.jsonl"
    original = path.read_text()
    assert original.count('"status":"error"') == 1
    path.write_text(original.replace('"status":"error"', '"status":"success"'))

    code, report = _verify_offline(capsule, tmp_path, monkeypatch)

    assert code == 1
    assert report["capsule_binding_ok"] is False


def test_openinference_mapping_and_what_it_leaves_out(
    tmp_path: Path, seal_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Content storage on: this test pins where the OpenInference content lands.
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    capsule, result = _ingest("openinference-traces-valid.json", tmp_path)

    call = json.loads((capsule / "model-calls.jsonl").read_text())
    assert call["gen_ai.request.model"] == "example-model"
    assert call["gen_ai.system"] == "example-provider"
    assert call["gen_ai.usage.input_tokens"] == 11
    assert call["gen_ai.usage.output_tokens"] == 7
    assert call["gen_ai.request.temperature"] == 0.1
    assert call["gen_ai.input.messages"] == "What is the capital of France?"
    assert call["gen_ai.output.messages"] == "Paris."
    tool = json.loads((capsule / "tool-calls.jsonl").read_text())
    assert tool["tool_name"] == "search"
    # Known gap, documented in the user guide: the flattened message keys are
    # not mapped, and their values are not stored.
    assert "llm.input_messages.0.message.content" in result.dropped_keys
    assert "llm.token_count.total" in result.dropped_keys
    assert "llm.input_messages.0" not in (capsule / "model-calls.jsonl").read_text()


def test_ingest_time_is_recorded_apart_from_export_times(
    tmp_path: Path, seal_config: Path
) -> None:
    before = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=2)
    capsule, _ = _ingest("openinference-traces-valid.json", tmp_path)

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    ingested_at = manifest["metadata"]["otlp.ingested_at"]
    parsed = datetime.datetime.fromisoformat(ingested_at.replace("Z", "+00:00"))
    assert before <= parsed <= datetime.datetime.now(datetime.timezone.utc)
    # created_at is copied from the earliest span, not observed here.
    assert manifest["created_at"] == "2026-07-07T10:40:00.000000Z"
    # env.lock describes the importing machine, so it carries the ingest time.
    env_lock = yaml.safe_load((capsule / "env.lock").read_text())
    assert env_lock["captured_at"] == ingested_at
    assert env_lock["runtime"]["wallclock_at_start"] == manifest["created_at"]
