"""Binding a Run:ai statement to a Run Capsule and to the Evidence Bundle made from it."""

from __future__ import annotations

import base64
import json
import shutil
import socket
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.runai import (
    RunAISourceError,
    derive_runai_evidence,
    verify_runai_evidence,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

FIXTURES = Path(__file__).parent.parent / "fixtures" / "runai"
SCOPE: dict[str, str] = {
    "source_version": "3.0",
    "cluster_id": "c1111111-1111-4111-8111-111111111111",
    "project_id": "4001",
    "workload_id": "a1111111-1111-4111-8111-111111111111",
    "audit_entity_type": "workload",
}


class _Case:
    """Exports, a signer and one captured capsule."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.workloads = tmp_path / "workloads.json"
        self.audit = tmp_path / "audit.json"
        shutil.copyfile(FIXTURES / "workloads.json", self.workloads)
        shutil.copyfile(FIXTURES / "audit.json", self.audit)
        self.key, self.pub = generate_keypair(tmp_path / "keys")
        self.signer = LocalSigner(self.key)

    def capsule(self, name: str = "run", output: str = "a") -> Path:
        return (
            CaptureOrchestrator(base_dir=self.tmp / f"runs-{name}")
            .run(command=[sys.executable, "-c", f"print({output!r})"])
            .capsule_dir
        )

    def derive(self, capsule: Path | None) -> dict[str, Any]:
        return derive_runai_evidence(
            self.workloads,
            self.audit,
            signer=self.signer,
            capsule_dir=capsule,
            **SCOPE,
        )

    def verify(self, envelope: dict[str, Any], **kwargs: Any) -> tuple[str, list[str]]:
        result = verify_runai_evidence(
            envelope,
            trusted_public_key_pem=self.signer.public_pem,
            workload_export=self.workloads,
            audit_export=self.audit,
            **kwargs,
        )
        return result.status, result.reasons

    def bundle(self, capsule: Path, name: str = "bundle.zip") -> Path:
        key, _ = generate_keypair(self.tmp / f"bundle-keys-{name}")
        return EvidenceBundleBuilder(
            capsule_dir=capsule,
            signer=LocalSigner(key),
            output_path=self.tmp / name,
        ).build()


@pytest.fixture
def case(tmp_path: Path) -> _Case:
    return _Case(tmp_path)


@pytest.fixture
def sealed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    return sealed_capsule(tmp_path / "sealed")


def _predicate(envelope: dict[str, Any]) -> dict[str, Any]:
    statement = json.loads(base64.b64decode(envelope["payload"]))
    predicate: dict[str, Any] = statement["predicate"]
    return predicate


def _run_id(capsule: Path) -> str:
    return str(yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"])


def _rewrite_member(bundle: Path, member: str, data: bytes) -> None:
    with zipfile.ZipFile(bundle) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    assert member in entries
    entries[member] = data
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)


# ── success ──────────────────────────────────────────────────────────────────


def test_a_bound_statement_names_the_capsule_and_verifies_against_it(case: _Case) -> None:
    capsule = case.capsule()
    envelope = case.derive(capsule)

    binding = _predicate(envelope)["capsule"]
    assert binding["run_id"] == _run_id(capsule)
    assert binding["capsule_hash"].startswith("sha256:")
    assert case.verify(envelope, capsule_dir=capsule) == ("PASS", [])


def test_the_bound_hash_is_the_one_the_evidence_bundle_signs(case: _Case) -> None:
    capsule = case.capsule()
    envelope = case.derive(capsule)
    bundle = case.bundle(capsule)

    with zipfile.ZipFile(bundle) as zf:
        subject = json.loads(zf.read("manifest.json"))["subject"]
    assert _predicate(envelope)["capsule"]["capsule_hash"] == subject["capsule_hash"]
    assert case.verify(envelope, bundle=bundle) == ("PASS", [])


def test_files_added_after_sealing_do_not_change_the_binding(
    case: _Case, sealed: Path
) -> None:
    envelope = case.derive(sealed)
    (sealed / "note.txt").write_text("added later\n")
    bundle = case.bundle(sealed)

    assert case.verify(envelope, capsule_dir=sealed) == ("PASS", [])
    assert case.verify(envelope, bundle=bundle) == ("PASS", [])


def _entries(root: Path) -> dict[str, tuple[int, bytes]]:
    """Every entry of *root*, hidden ones too: modification time and bytes."""
    return {
        path.relative_to(root).as_posix(): (
            path.lstat().st_mtime_ns,
            path.read_bytes() if path.is_file() else b"",
        )
        for path in [root, *root.rglob("*")]
    }


def test_binding_and_checking_leave_the_sealed_capsule_as_it_was_and_use_no_network(
    case: _Case, sealed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("network access")

    bundle = case.bundle(sealed)
    before = _entries(sealed)
    assert any(name.startswith(".seal/") for name in before)
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)

    envelope = case.derive(sealed)

    assert case.verify(envelope, capsule_dir=sealed, bundle=bundle) == ("PASS", [])
    assert _entries(sealed) == before


def test_an_unbound_statement_is_unchanged(case: _Case) -> None:
    envelope = case.derive(None)

    # Absent, not null: an older verifier rejects a field it does not know.
    assert "capsule" not in _predicate(envelope)
    assert case.verify(envelope) == ("PASS", [])


# ── what cannot be checked is UNKNOWN ────────────────────────────────────────


def test_a_bound_statement_without_capsule_or_bundle_is_unknown(case: _Case) -> None:
    envelope = case.derive(case.capsule())

    assert case.verify(envelope) == ("UNKNOWN", ["capsule_not_supplied"])


def test_an_unbound_statement_cannot_vouch_for_a_capsule(case: _Case) -> None:
    capsule = case.capsule()

    assert case.verify(case.derive(None), capsule_dir=capsule) == (
        "UNKNOWN",
        ["statement_has_no_capsule_binding"],
    )


@pytest.mark.parametrize(
    ("option", "reason"), [("capsule_dir", "capsule_unreadable"), ("bundle", "bundle_unreadable")]
)
def test_a_missing_capsule_or_bundle_is_unknown(case: _Case, option: str, reason: str) -> None:
    envelope = case.derive(case.capsule())

    assert case.verify(envelope, **{option: case.tmp / "nothing"}) == ("UNKNOWN", [reason])


# ── tampered input ───────────────────────────────────────────────────────────


def test_a_changed_capsule_is_invalid(case: _Case) -> None:
    capsule = case.capsule()
    envelope = case.derive(capsule)
    with (capsule / "trace.jsonl").open("a") as handle:
        handle.write('{"added": true}\n')

    assert case.verify(envelope, capsule_dir=capsule) == ("INVALID", ["capsule_mismatch"])


def test_another_capsule_is_invalid(case: _Case) -> None:
    envelope = case.derive(case.capsule("one", "a"))
    other = case.capsule("two", "b")

    assert case.verify(envelope, capsule_dir=other) == ("INVALID", ["capsule_mismatch"])
    assert case.verify(envelope, bundle=case.bundle(other)) == (
        "INVALID",
        ["capsule_not_in_bundle"],
    )


def test_a_changed_sealed_capsule_file_is_invalid(case: _Case, sealed: Path) -> None:
    envelope = case.derive(sealed)
    with (sealed / "trace.jsonl").open("a") as handle:
        handle.write('{"added": true}\n')

    assert case.verify(envelope, capsule_dir=sealed) == ("INVALID", ["capsule_seal_invalid"])


def test_a_changed_bundle_member_is_invalid(case: _Case) -> None:
    capsule = case.capsule()
    envelope = case.derive(capsule)
    bundle = case.bundle(capsule)
    _rewrite_member(bundle, "run-capsule/trace.jsonl", b'{"changed": true}\n')

    assert case.verify(envelope, bundle=bundle) == ("INVALID", ["bundle_invalid"])


def test_an_edited_binding_breaks_the_signature(case: _Case) -> None:
    envelope = case.derive(case.capsule("one", "a"))
    other = case.capsule("two", "b")
    statement = json.loads(base64.b64decode(envelope["payload"]))
    statement["predicate"]["capsule"] = _predicate(case.derive(other))["capsule"]
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()

    assert case.verify(envelope, capsule_dir=other) == (
        "INVALID",
        ["signature_or_statement_invalid"],
    )


# ── capsules that are refused at import ──────────────────────────────────────


def test_a_capsule_with_a_broken_seal_is_refused(case: _Case, sealed: Path) -> None:
    with (sealed / "trace.jsonl").open("a") as handle:
        handle.write('{"added": true}\n')

    with pytest.raises(RunAISourceError, match="seal"):
        case.derive(sealed)


def test_a_capsule_holding_a_link_is_refused(case: _Case) -> None:
    capsule = case.capsule()
    (capsule / "outputs" / "link").symlink_to(case.workloads)

    with pytest.raises(RunAISourceError, match="link"):
        case.derive(capsule)


@pytest.mark.parametrize(
    "manifest",
    [
        None,
        "[]\n",
        "schema_version: '0.1'\n",
        ": :\n",
        "run_id: 5\n",
        pytest.param("run_id: r\n# " + "x" * (4 * 1024 * 1024), id="oversized"),
    ],
)
def test_a_directory_without_a_usable_run_id_is_refused(
    case: _Case, manifest: str | None
) -> None:
    capsule = case.tmp / "not-a-capsule"
    capsule.mkdir()
    if manifest is not None:
        (capsule / "capsule.yaml").write_text(manifest)

    with pytest.raises(RunAISourceError, match="capsule"):
        case.derive(capsule)
    # The same directory at verify time is uncheckable, not a crash.
    bound = case.derive(case.capsule())
    assert case.verify(bound, capsule_dir=capsule) == ("UNKNOWN", ["capsule_unreadable"])


def test_a_file_that_is_no_bundle_is_unknown(case: _Case) -> None:
    envelope = case.derive(case.capsule())

    assert case.verify(envelope, bundle=case.workloads) == ("UNKNOWN", ["bundle_unreadable"])


# ── command line ─────────────────────────────────────────────────────────────


def _cli(*args: str | Path) -> tuple[int, str]:
    result = CliRunner().invoke(
        app, ["evidence", "runai", *map(str, args)], env={"COLUMNS": "200"}
    )
    return result.exit_code, result.output


def _import_args(case: _Case, capsule: Path, output: Path) -> list[str | Path]:
    return [
        "import",
        "--workloads", case.workloads,
        "--audit", case.audit,
        "--source-version", SCOPE["source_version"],
        "--cluster-id", SCOPE["cluster_id"],
        "--project-id", SCOPE["project_id"],
        "--workload-id", SCOPE["workload_id"],
        "--audit-entity-type", SCOPE["audit_entity_type"],
        "--key", case.key,
        "--capsule", capsule,
        "-o", output,
    ]  # fmt: skip


def test_cli_binds_and_verifies_against_capsule_and_bundle(case: _Case) -> None:
    capsule = case.capsule()
    statement = case.tmp / "runai.intoto.json"

    code, out = _cli(*_import_args(case, capsule, statement))
    assert code == 0, out
    checked: list[str | Path] = [
        "verify", statement, "--pubkey", case.pub,
        "--workloads", case.workloads, "--audit", case.audit,
    ]  # fmt: skip
    for option, value in (("--capsule", capsule), ("--bundle", case.bundle(capsule))):
        code, out = _cli(*checked, option, value)
        assert (code, out.strip()) == (0, "PASS")
    code, out = _cli(*checked)
    assert code == 3 and "capsule_not_supplied" in out


@pytest.mark.parametrize("inside", ["runai.intoto.json", "outputs/runai.intoto.json"])
def test_cli_refuses_to_write_inside_the_bound_capsule(case: _Case, inside: str) -> None:
    capsule = case.capsule()

    code, out = _cli(*_import_args(case, capsule, capsule / inside))

    assert code == 2 and "inside" in out and "capsule" in out, out
    assert not (capsule / inside).exists()


def test_cli_writes_nothing_for_a_refused_capsule(case: _Case) -> None:
    statement = case.tmp / "runai.intoto.json"

    code, out = _cli(*_import_args(case, case.tmp / "nothing", statement))

    assert code == 2 and "cannot be read" in out, out
    assert not statement.exists()
