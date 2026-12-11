"""Ratchet (ADR-0089): unsafe node ids, damaged state and an ambiguous registry.

Each of these used to escape as a bare ``ValueError`` / pydantic traceback, write
outside the ratchet directory, or let the registry hold two keys for one epoch.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.cli.seal_propose import seal_app
from novafabric.trust.novaseal.ratchet import (
    EpochRegistry,
    RatchetError,
    RatchetSigner,
    init_ratchet,
    load_state,
    rotate,
)


@pytest.fixture()
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "ratchet"
    monkeypatch.setenv("NOVAFABRIC_RATCHET_DIR", str(directory))
    return directory


def _registry(state_dir: Path) -> Path:
    return state_dir / "epoch-registry.jsonl"


def _other_pem() -> str:
    return (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


# --------------------------------------------------------------------------- node id


@pytest.mark.parametrize("node_id", ["../escape", "a/b", "..", "", "a\\b", "x\x00y"])
def test_unsafe_node_id_is_refused_and_nothing_is_written(
    state_dir: Path, tmp_path: Path, node_id: str
) -> None:
    with pytest.raises(RatchetError, match="node_id"):
        init_ratchet(node_id, state_dir)
    assert not (tmp_path / "escape.json").exists()
    assert not _registry(state_dir).exists()


@pytest.mark.parametrize("call", [load_state, rotate, RatchetSigner])
def test_unsafe_node_id_refused_on_read_paths(state_dir: Path, call: object) -> None:
    with pytest.raises(RatchetError, match="node_id"):
        call("../escape", state_dir)  # type: ignore[operator]


def test_safe_node_id_with_dots_and_dashes_still_works(state_dir: Path) -> None:
    state = init_ratchet("node-a.rack_1", state_dir)
    assert state.epoch == 0
    assert (state_dir / "node-a.rack_1.json").is_file()


def test_cli_init_unsafe_node_id_exits_cleanly(state_dir: Path) -> None:
    result = CliRunner().invoke(seal_app, ["ratchet", "init", "--node-id", "../escape"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert not (state_dir.parent / "escape.json").exists()


# --------------------------------------------------------------------------- state file


@pytest.mark.parametrize("bad_key", ["zz" * 32, "ab" * 16, "", "abc"])
def test_bad_chain_key_is_a_ratchet_error_everywhere(state_dir: Path, bad_key: str) -> None:
    init_ratchet("node-a", state_dir)
    path = state_dir / "node-a.json"
    doc = json.loads(path.read_text())
    doc["chain_key_hex"] = bad_key
    path.write_text(json.dumps(doc))
    for call in (load_state, rotate, RatchetSigner):
        with pytest.raises(RatchetError, match="corrupt ratchet state"):
            call("node-a", state_dir)  # type: ignore[operator]


def test_good_state_still_loads_and_rotates(state_dir: Path) -> None:
    init_ratchet("node-a", state_dir)
    assert rotate("node-a", state_dir).epoch == 1
    assert load_state("node-a", state_dir).epoch == 1


def test_reinit_after_lost_state_is_refused(state_dir: Path) -> None:
    init_ratchet("node-a", state_dir)
    rotate("node-a", state_dir)
    before = _registry(state_dir).read_bytes()
    (state_dir / "node-a.json").unlink()
    with pytest.raises(RatchetError, match="already has keys"):
        init_ratchet("node-a", state_dir)
    assert _registry(state_dir).read_bytes() == before
    assert not (state_dir / "node-a.json").exists()


def test_reinit_refusal_is_per_node(state_dir: Path) -> None:
    init_ratchet("node-a", state_dir)
    assert init_ratchet("node-b", state_dir).epoch == 0


# --------------------------------------------------------------------------- registry


def test_corrupt_registry_line_is_a_ratchet_error_naming_the_line(state_dir: Path) -> None:
    init_ratchet("node-a", state_dir)
    with _registry(state_dir).open("a") as fh:
        fh.write("{not json\n")
    registry = EpochRegistry(state_dir)
    with pytest.raises(RatchetError, match="line 2"):
        registry.records("node-a")
    # A damaged registry is never read as "no newer epoch".
    with pytest.raises(RatchetError):
        registry.check_monotonic("node-a", 0)
    with pytest.raises(RatchetError):
        registry.latest_epoch("node-a")


def test_verify_is_false_not_a_traceback_on_a_corrupt_registry(state_dir: Path) -> None:
    init_ratchet("node-a", state_dir)
    signer = RatchetSigner("node-a", state_dir)
    sig = signer.sign(b"payload")
    registry = EpochRegistry(state_dir)
    assert registry.verify("node-a", 0, b"payload", sig) is True
    with _registry(state_dir).open("a") as fh:
        fh.write('{"node_id": "node-a"}\n')  # valid JSON, missing fields
    assert registry.verify("node-a", 0, b"payload", sig) is False


def test_two_keys_for_one_epoch_never_verify(state_dir: Path) -> None:
    init_ratchet("node-a", state_dir)
    signer = RatchetSigner("node-a", state_dir)
    sig = signer.sign(b"payload")
    forged = {
        "node_id": "node-a",
        "epoch": 0,
        "public_key_pem": _other_pem(),
        "rotated_at": "2026-12-11T00:00:00+00:00",
    }
    with _registry(state_dir).open("a") as fh:
        fh.write(json.dumps(forged) + "\n")
    registry = EpochRegistry(state_dir)
    with pytest.raises(RatchetError, match="different keys"):
        registry.public_key("node-a", 0)
    assert registry.verify("node-a", 0, b"payload", sig) is False


def test_a_repeated_identical_record_still_verifies(state_dir: Path) -> None:
    init_ratchet("node-a", state_dir)
    line = _registry(state_dir).read_text().splitlines()[0]
    with _registry(state_dir).open("a") as fh:
        fh.write(line + "\n")
    signer = RatchetSigner("node-a", state_dir)
    assert EpochRegistry(state_dir).verify("node-a", 0, b"x", signer.sign(b"x")) is True


def test_registry_entry_that_is_not_pem_is_a_ratchet_error(state_dir: Path) -> None:
    state_dir.mkdir(parents=True)
    bad = {
        "node_id": "node-a",
        "epoch": 0,
        "public_key_pem": "not a key",
        "rotated_at": "2026-12-11T00:00:00+00:00",
    }
    _registry(state_dir).write_text(json.dumps(bad) + "\n")
    registry = EpochRegistry(state_dir)
    with pytest.raises(RatchetError, match="not a PEM public key"):
        registry.public_key("node-a", 0)
    assert registry.verify("node-a", 0, b"x", b"\x00" * 64) is False


def test_missing_registry_is_still_empty(state_dir: Path) -> None:
    assert EpochRegistry(state_dir).records() == []
    assert EpochRegistry(state_dir).latest_epoch("node-a") is None
