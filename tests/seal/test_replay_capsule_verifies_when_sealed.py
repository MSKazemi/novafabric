"""A sealed replay capsule verifies: nothing is written into it after its seal.

A mocked replay writes ``replay_result.yaml`` into its own capsule, and the signed
manifest names that file. It has to be there before the seal is made.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.replay import _engine
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags
from novafabric.trust.novaseal.capsule_verify import capsule_digest_binding

from ._x509_pki import make_pki

runner = CliRunner()
RESULT = "replay_result.yaml"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sealing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A NovaSeal profile with a CA-issued key: every new capsule is sealed."""
    pki = make_pki("replay")
    (tmp_path / "seal.key").write_bytes(pki.leaf.key_pem)
    (tmp_path / "seal.crt").write_bytes(pki.leaf.cert_pem)
    (tmp_path / "ca.pem").write_bytes(pki.root.cert_pem + pki.intermediate.cert_pem)
    (tmp_path / "novaseal.yaml").write_text(
        f"profile: local\nkey_path: {tmp_path / 'seal.key'}\ncert_path: {tmp_path / 'seal.crt'}\n"
        f"tsa_url: \nmerkle_db: {tmp_path / 'merkle.db'}\nca_bundle: {tmp_path / 'ca.pem'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "novaseal.yaml"))


def _capture(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    capsule = orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir
    assert (capsule / ".seal" / "manifest.dsse").is_file()
    return capsule


def _signing_key(tmp_path: Path) -> Path:
    path = tmp_path / "attest.pem"
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


def _attest_replay(capsule: Path, tmp_path: Path, out: str) -> Any:
    return runner.invoke(
        app,
        ["evidence", "attest-replay", str(capsule), "--key", str(_signing_key(tmp_path)),
         "--output-dir", str(tmp_path / out), "-o", str(tmp_path / f"{out}.intoto.json")],
    )


def _only_replay(base: Path) -> Path:
    (replay,) = [p for p in base.iterdir() if p.is_dir()]
    return replay


def _assert_covered(replay: Path) -> None:
    """Everything in the sealed replay capsule is what its signed manifest lists."""
    binding = capsule_digest_binding(replay)
    assert binding is not None
    assert (binding.ok, binding.unsealed_refs, binding.unlisted) == (True, (), ())
    manifest = yaml.safe_load((replay / "capsule.yaml").read_text())
    assert RESULT in manifest["evidence_digests"]


@pytest.mark.usefixtures("sealing")
def test_a_sealed_replay_capsule_verifies_and_is_attested(tmp_path: Path) -> None:
    first = _attest_replay(_capture(tmp_path), tmp_path, "replays")
    assert first.exit_code == 0, first.output
    replay = _only_replay(tmp_path / "replays")

    plain = runner.invoke(app, ["verify", str(replay)])
    assert plain.exit_code == 0, plain.output
    strict = runner.invoke(app, ["verify", "--strict", str(replay)])
    assert strict.exit_code == 0, strict.output
    _assert_covered(replay)

    again = _attest_replay(replay, tmp_path, "again")
    assert again.exit_code == 0, again.output
    _assert_covered(_only_replay(tmp_path / "again"))


@pytest.mark.usefixtures("sealing")
def test_the_sealed_result_is_the_whole_result(tmp_path: Path) -> None:
    """What the engine returns and what is sealed say the same, source seal included."""
    capsule = _capture(tmp_path)
    flags = ReplayFlags(mode="mocked", output_dir=tmp_path / "replays")
    result = ReplayEngine(capsule_dir=capsule, flags=flags, base_dir=tmp_path / "replays").run()

    replay = tmp_path / "replays" / result.replay_id
    stored = yaml.safe_load((replay / RESULT).read_text())
    assert stored == yaml.safe_load(yaml.dump(result.as_dict()))
    assert stored["capsule_seal"]["state"] == "verified"
    assert stored["fidelity"]["verdict"] == "faithful"
    _assert_covered(replay)


@pytest.mark.usefixtures("sealing")
def test_changing_the_result_after_sealing_still_fails_verify(tmp_path: Path) -> None:
    assert _attest_replay(_capture(tmp_path), tmp_path, "replays").exit_code == 0
    replay = _only_replay(tmp_path / "replays")
    (replay / RESULT).write_text((replay / RESULT).read_text() + "status: success\n")

    assert runner.invoke(app, ["verify", str(replay)]).exit_code == 1
    refused = _attest_replay(replay, tmp_path, "again")
    assert refused.exit_code != 0, refused.output
    assert not (tmp_path / "again.intoto.json").exists()


def test_an_unsealed_replay_still_writes_its_result(tmp_path: Path) -> None:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    capsule = orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir
    flags = ReplayFlags(mode="mocked", output_dir=tmp_path / "replays")
    result = ReplayEngine(capsule_dir=capsule, flags=flags, base_dir=tmp_path / "replays").run()

    replay = tmp_path / "replays" / result.replay_id
    assert not (replay / ".seal").exists()
    assert yaml.safe_load((replay / RESULT).read_text())["status"] == "success"


@pytest.mark.usefixtures("sealing")
def test_a_failing_fidelity_check_still_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The result is now built inside finalization, which swallows errors: ours must not be."""
    capsule = _capture(tmp_path)

    def _boom(**_: Any) -> None:
        raise RuntimeError("fidelity failed")

    monkeypatch.setattr(_engine, "compute_fidelity", _boom)
    flags = ReplayFlags(mode="mocked", output_dir=tmp_path / "replays")
    with pytest.raises(RuntimeError, match="fidelity failed"):
        ReplayEngine(capsule_dir=capsule, flags=flags, base_dir=tmp_path / "replays").run()
    replay = _only_replay(tmp_path / "replays")
    assert not (replay / ".seal").exists()
