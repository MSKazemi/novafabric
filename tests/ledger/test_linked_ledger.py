"""A link on a ledger write path refuses before anything is written."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleEntryError, CapsuleLinkError
from novafabric.cli.main import app
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.trust.ledger import anchor_capsule, build_checkpoint, write_chain
from novafabric.trust.ledger._checkpoint import checkpoint_path, write_checkpoint

runner = CliRunner()


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "01HXAY7M5JZ8R7K4P9DPBYK2WX"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: x\n")
    (capsule / "model-calls.jsonl").write_text(json.dumps({"n": 0}) + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps({"tool": "db"}) + "\n")
    return capsule


def _snapshot(root: Path) -> dict[str, object]:
    """Every entry under *root*, links not followed, with what it holds."""
    found: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            found[name] = ("link", str(path.readlink()))
        else:
            found[name] = path.read_bytes() if path.is_file() else "dir"
    return found


def _plant(tmp_path: Path, capsule: Path, case: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim").write_text("keep\n")
    ledger = capsule / ".ledger"
    if case == "linked-dir":
        ledger.symlink_to(outside, target_is_directory=True)
    elif case == "dangling-dir":
        ledger.symlink_to(tmp_path / "nowhere", target_is_directory=True)
    elif case == "ledger-is-a-file":
        ledger.write_text("x")
    else:
        # The last output written, so an earlier write would show.
        ledger.mkdir()
        name = "checkpoint.json" if case == "linked-checkpoint" else "tool-calls.chain.json"
        (ledger / name).symlink_to(outside / "victim")


CASES = [
    "linked-dir",
    "dangling-dir",
    "ledger-is-a-file",
    "linked-checkpoint",
    "linked-chain",
]


@pytest.mark.parametrize("case", CASES)
def test_anchor_refuses_and_writes_nothing(tmp_path: Path, case: str) -> None:
    capsule = _capsule(tmp_path)
    priv, _ = generate_keypair(tmp_path / "keys")
    _plant(tmp_path, capsule, case)
    before = _snapshot(tmp_path)

    with pytest.raises(CapsuleEntryError):
        anchor_capsule(capsule, LocalSigner(priv))

    assert _snapshot(tmp_path) == before


def test_cli_anchor_refuses_a_linked_ledger(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    priv, _ = generate_keypair(tmp_path / "keys")
    _plant(tmp_path, capsule, "linked-dir")
    before = _snapshot(tmp_path)

    res = runner.invoke(app, ["ledger", "anchor", str(capsule), "--key", str(priv)])

    assert res.exit_code != 0
    assert "symlink" in res.output
    assert _snapshot(tmp_path) == before


def test_attest_replay_anchor_refuses_before_it_signs(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    priv, _ = generate_keypair(tmp_path / "keys")
    _plant(tmp_path, capsule, "linked-dir")
    before = _snapshot(tmp_path)
    output = tmp_path / "attestation.json"

    res = runner.invoke(
        app,
        ["evidence", "attest-replay", str(capsule), "--key", str(priv),
         "--mode", "forensic", "--anchor", "-o", str(output)],
    )

    assert res.exit_code != 0
    assert "symlink" in res.output
    assert _snapshot(tmp_path) == before


def test_write_chain_refuses_a_linked_directory(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule, "linked-dir")
    before = _snapshot(tmp_path)

    with pytest.raises(CapsuleLinkError):
        write_chain(capsule, "model-calls")

    assert _snapshot(tmp_path) == before


def test_write_checkpoint_refuses_a_linked_directory(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    write_chain(capsule, "model-calls")
    record = build_checkpoint(capsule, node_id="n", epoch=0, epoch_pubkey="k")
    (capsule / ".ledger").rename(tmp_path / "moved")
    (capsule / ".ledger").symlink_to(tmp_path / "moved", target_is_directory=True)
    before = _snapshot(tmp_path)

    with pytest.raises(CapsuleLinkError):
        write_checkpoint(checkpoint_path(capsule), record)

    assert _snapshot(tmp_path) == before
