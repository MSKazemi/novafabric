"""Commands that add a file to a sealed capsule keep ``nova verify --strict`` passing.

Each test seals a real capture, runs one command against it, then checks the capsule the
way an auditor would: ``nova verify --strict`` exits 0. A command that refuses must also
leave every byte of the capsule as it was.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli.main import app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _capture,
    _isolated,
    sealing,
)

runner = CliRunner()


def _snapshot(capsule: Path) -> dict[str, bytes]:
    return {str(p.relative_to(capsule)): p.read_bytes() for p in capsule.rglob("*") if p.is_file()}


def _strict(capsule: Path) -> tuple[int, str]:
    result = runner.invoke(app, ["verify", "--strict", str(capsule)])
    return result.exit_code, " ".join(result.output.split())


def _key(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.pem"
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


@pytest.mark.usefixtures("_isolated", "sealing")
def test_comment_add_on_a_sealed_capsule_refuses_and_writes_nothing(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _snapshot(capsule)

    result = runner.invoke(app, ["comment", "add", "--subject", str(capsule), "--body", "a note"])

    assert result.exit_code != 0, result.output
    assert _snapshot(capsule) == before
    assert _strict(capsule)[0] == 0


@pytest.mark.usefixtures("_isolated", "sealing")
def test_ledger_anchor_on_a_sealed_capsule_is_documented_strict_failure(tmp_path: Path) -> None:
    """Documented behaviour (f56995a54): anchoring after seal leaves .ledger/, which default
    --strict reports as files-not-covered. Plain verify still passes."""
    capsule = _capture(tmp_path)

    anchored = runner.invoke(app, ["ledger", "anchor", str(capsule), "--key", str(_key(tmp_path))])

    assert anchored.exit_code == 0, anchored.output
    assert runner.invoke(app, ["verify", str(capsule)]).exit_code == 0
    code, output = _strict(capsule)
    assert code == 1, output
    assert "files-not-covered" in output and ".ledger/" in output, output


@pytest.mark.usefixtures("_isolated", "sealing")
def test_ledger_anchor_keeps_strict_verification_with_the_ledger_key(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    key = _key(tmp_path)
    public = tmp_path / "ledger.pub.pem"
    public.write_bytes(
        Ed25519PrivateKey.from_private_bytes(
            serialization.load_pem_private_key(key.read_bytes(), password=None).private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )
        )
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    assert runner.invoke(app, ["ledger", "anchor", str(capsule), "--key", str(key)]).exit_code == 0

    result = runner.invoke(
        app, ["verify", "--strict", "--ledger-pubkey", str(public), str(capsule)]
    )

    assert result.exit_code == 0, result.output


@pytest.mark.usefixtures("_isolated", "sealing")
def test_experiment_run_items_stay_strictly_verifiable(tmp_path: Path) -> None:
    dataset = tmp_path / "data.jsonl"
    dataset.write_text('{"item_id": "item-1", "input": "hello"}\n')
    result = runner.invoke(
        app,
        [
            "experiment", "run", "--dataset", str(dataset), "--target", "stub-agent@1.0.0",
            "--runs-dir", str(tmp_path / "items"), "--experiments-dir", str(tmp_path / "exps"),
            sys.executable, "-c", "import sys; print(sys.argv[1])", "{input}",
        ],
    )  # fmt: skip
    assert result.exit_code in (0, 2), result.output
    items = sorted(p for p in (tmp_path / "items").rglob("capsule.yaml"))
    assert items, result.output
    for manifest in items:
        code, output = _strict(manifest.parent)
        assert code == 0, output


@pytest.mark.usefixtures("_isolated", "sealing")
def test_migrate_never_changes_a_sealed_source(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _snapshot(capsule)

    runner.invoke(app, ["migrate", str(capsule), "--output", str(tmp_path / "migrated")])

    assert _snapshot(capsule) == before
    assert _strict(capsule)[0] == 0


@pytest.mark.usefixtures("_isolated", "sealing")
def test_registry_consumption_never_changes_a_sealed_file(tmp_path: Path) -> None:
    from novafabric.registry.service import record_asset_consumption

    capsule = _capture(tmp_path)
    before = _snapshot(capsule)

    with contextlib.suppress(SealedCapsuleError):
        record_asset_consumption("tool@1.0.0", "development", capsule)

    after = _snapshot(capsule)
    assert {name: after[name] for name in before} == before
