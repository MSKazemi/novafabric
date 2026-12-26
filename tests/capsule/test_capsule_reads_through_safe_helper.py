"""Readers that opened a capsule file by name now open it through ``_capsule_fs``.

A hostile capsule holds a symbolic link or a FIFO where a file is expected. Each
reader refuses it, or carries on without it: it never reads the link's target and
never blocks. The canary is in the target.

Where a command refuses links before it reads, the check is switched off to stand
for a link planted after it ran.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
import yaml

from novafabric._capsule_fs import CapsuleEntryError, capsule_roots_held

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="POSIX links and FIFOs"),
    pytest.mark.timeout(30),
]

CANARY = "CANARY-SAFE-READS-7d41"
RUN = "01HZ8T0A00YZ2K7N9DPBYK2W01"
KINDS = pytest.mark.parametrize("kind", ["link", "fifo"])


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / RUN
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "inputs").mkdir()
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": RUN, "deployment_environment": "prod"})
    )
    (capsule / "model-calls.jsonl").write_text(json.dumps({"n": 0}) + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps({"tool": "db"}) + "\n")
    return capsule


def _plant(tmp_path: Path, path: Path, kind: str, content: str | bytes | None = None) -> Path:
    """Put a link to a file outside, or a FIFO, at *path*; return the outside file.

    Without *content* the outside file holds what *path* held, or the canary.
    """
    outside = tmp_path / "outside" / path.name
    outside.parent.mkdir(exist_ok=True)
    if content is None:
        content = path.read_bytes() if path.is_file() else CANARY
    outside.write_bytes(content.encode() if isinstance(content, str) else content)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    if kind == "link":
        path.symlink_to(outside)
    else:
        os.mkfifo(path)
    return outside


# -- the accountability ledger -------------------------------------------------


def _anchored(tmp_path: Path) -> Path:
    from novafabric.evidence.signing import LocalSigner, generate_keypair
    from novafabric.trust.ledger import anchor_capsule

    capsule = _capsule(tmp_path)
    private, _ = generate_keypair(tmp_path / "keys")
    anchor_capsule(capsule, LocalSigner(private))
    return capsule


@KINDS
def test_a_chain_is_not_built_from_a_planted_stream(tmp_path: Path, kind: str) -> None:
    from novafabric.trust.ledger._chain import build_chain

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / "model-calls.jsonl", kind)
    with pytest.raises(CapsuleEntryError):
        build_chain(capsule, "model-calls")


@KINDS
def test_ledger_verify_fails_a_planted_stream(tmp_path: Path, kind: str) -> None:
    from novafabric.trust.ledger._verify import LedgerExit, verify_ledger

    capsule = _anchored(tmp_path)
    assert verify_ledger(capsule).ok
    # The same bytes outside: following the link would verify them.
    _plant(tmp_path, capsule / "model-calls.jsonl", kind)
    verdict = verify_ledger(capsule)
    assert not verdict.ok
    assert verdict.exit is LedgerExit.TAMPER


@KINDS
def test_a_planted_sidecar_chain_is_refused(tmp_path: Path, kind: str) -> None:
    from novafabric.trust.ledger._chain import verify_chain
    from novafabric.trust.ledger._verify import LedgerExit, verify_ledger

    capsule = _anchored(tmp_path)
    _plant(tmp_path, capsule / ".ledger" / "model-calls.chain.json", kind)
    with pytest.raises(CapsuleEntryError):
        verify_chain(capsule, "model-calls")
    assert verify_ledger(capsule).exit is LedgerExit.TAMPER


@KINDS
def test_a_planted_checkpoint_is_unreadable(tmp_path: Path, kind: str) -> None:
    from novafabric.trust.ledger._verify import verify_ledger

    capsule = _anchored(tmp_path)
    _plant(tmp_path, capsule / ".ledger" / "checkpoint.json", kind)
    verdict = verify_ledger(capsule)
    assert not verdict.ok
    assert verdict.checkpoint_unreadable


@KINDS
def test_a_planted_checkpoint_is_not_cited(tmp_path: Path, kind: str) -> None:
    from novafabric.cli.evidence import _existing_ledger_ref

    capsule = _capsule(tmp_path)
    _plant(
        tmp_path,
        capsule / ".ledger" / "checkpoint.json",
        kind,
        json.dumps({"checkpoint_id": CANARY}),
    )
    assert _existing_ledger_ref(capsule) is None


def test_the_ledger_limits_do_not_count_a_linked_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import console_read

    capsule = _capsule(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "model-calls.chain.json").write_text("[" + "0," * 100 + "0]")
    (capsule / ".ledger").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(console_read, "_MAX_CHAIN_COMMAS", 5)
    stores: Any = SimpleNamespace(deadline=None)
    console_read._LedgerBudget(stores, capsule).take("model-calls")


# -- safety cases ----------------------------------------------------------------


def _compiler() -> Any:
    from novafabric.safetycase.compiler import SafetyCaseCompiler

    compiler = SafetyCaseCompiler()
    compiler._evidence_counter = 0
    return compiler


@KINDS
@pytest.mark.parametrize(
    ("rel", "resolve"),
    [
        ("completeness.json", lambda c, cap: c._resolve_completeness(cap)),
        ("criterion-bindings.json", lambda c, cap: c._resolve_criterion_binding(cap)),
        ("attestations/reperformance.json", lambda c, cap: c._resolve_replay(cap, "record")),
    ],
    ids=["completeness", "binding", "replay"],
)
def test_a_safety_case_takes_no_evidence_from_a_planted_file(
    tmp_path: Path, kind: str, rel: str, resolve: Callable[[Any, Path], object]
) -> None:
    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / rel, kind, json.dumps({"bindings": [], "note": CANARY}))
    assert resolve(_compiler(), capsule) is None


def _passing_eval() -> str:
    return json.dumps(
        {"consensus_verdict": "pass", "successes": 100, "sample_size": 100, "judges": ["a"]}
    )


@KINDS
def test_a_planted_eval_result_cannot_support_a_claim(tmp_path: Path, kind: str) -> None:
    from novafabric.safetycase.compiler import BackingState

    capsule = _capsule(tmp_path)
    (capsule / "eval-results").mkdir()
    (capsule / "eval-results" / "real.json").write_text(_passing_eval())
    _plant(tmp_path, capsule / "eval-results" / "planted.json", kind, _passing_eval())
    resolved = _compiler()._resolve_eval(capsule)
    assert resolved.state is BackingState.CONTESTED
    assert "eval-results/planted.json" in resolved.contest_reason


def test_a_linked_eval_directory_names_nothing_outside(tmp_path: Path) -> None:
    from novafabric.safetycase.compiler import BackingState

    capsule = _capsule(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / f"{CANARY}.json").write_text(_passing_eval())
    (capsule / "eval-results").symlink_to(outside, target_is_directory=True)
    resolved = _compiler()._resolve_eval(capsule)
    assert resolved.state is BackingState.CONTESTED
    assert CANARY not in resolved.contest_reason


# -- capture, capsule and migration readers ------------------------------------


@KINDS
@pytest.mark.parametrize(
    ("module", "function"),
    [
        ("_capsule", "_count_lines"),
        ("a2a", "_count_jsonl"),
        ("google_adk", "_count_jsonl"),
        ("openai_agents", "_count_jsonl"),
    ],
)
def test_adapters_do_not_count_a_planted_stream(
    tmp_path: Path, kind: str, module: str, function: str
) -> None:
    import importlib

    count = getattr(importlib.import_module(f"novafabric.adapters.{module}"), function)
    capsule = _capsule(tmp_path)
    assert count(capsule / "tool-calls.jsonl") == 1
    assert count(capsule / "absent.jsonl") == 0
    _plant(tmp_path, capsule / "tool-calls.jsonl", kind)
    with pytest.raises(CapsuleEntryError):
        count(capsule / "tool-calls.jsonl")


@KINDS
def test_the_policy_reader_takes_nothing_from_a_planted_manifest(
    tmp_path: Path, kind: str
) -> None:
    from novafabric.policy._environment import deployment_environment_from_capsule

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / "capsule.yaml", kind)
    assert deployment_environment_from_capsule(capsule) is None


@KINDS
def test_a_replaced_manifest_is_not_hashed_through_a_planted_file(
    tmp_path: Path, kind: str
) -> None:
    from novafabric.capsule._recorded_manifest import _sha256_of

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / "capsule.yaml", kind)
    with pytest.raises(CapsuleEntryError):
        _sha256_of(capsule / "capsule.yaml")


@KINDS
def test_orphan_recovery_refuses_a_planted_manifest(tmp_path: Path, kind: str) -> None:
    from novafabric.capsule.orphan import OrphanManager, OrphanManifestError

    spool = tmp_path / "spool"
    child = spool / RUN
    child.mkdir(parents=True)
    parent = "01HZ8T0A00YZ2K7N9DPBYK2W02"
    _plant(tmp_path, child / "capsule.json", kind, json.dumps({"parent_run_id": parent}))
    manager = OrphanManager(spool, pending_parent_timeout_s=0, clock_fn=lambda: 1e12)
    with pytest.raises(OrphanManifestError):
        manager._read_capsule(RUN)
    assert manager.check_orphan_timeouts() == []
    assert not (spool / parent).exists()


@KINDS
def test_the_parent_tracker_refuses_a_planted_manifest(tmp_path: Path, kind: str) -> None:
    from novafabric.capsule.writer import ParentCapsuleTracker

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / "capsule.json", kind, json.dumps({"note": CANARY}))
    with pytest.raises(CapsuleEntryError):
        ParentCapsuleTracker(capsule)._read_manifest()


@KINDS
def test_a_capsule_migration_reads_no_planted_manifest(tmp_path: Path, kind: str) -> None:
    from novafabric.capsule_migration._converter import CapsuleMigrationError, _read_mapping

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / "capsule.yaml", kind)
    with pytest.raises(CapsuleMigrationError):
        _read_mapping(capsule / "capsule.yaml", yaml.safe_load)


@KINDS
def test_a_migration_edge_does_not_hash_a_planted_source(tmp_path: Path, kind: str) -> None:
    from novafabric.capsule_migration._converter import CapsuleMigrator

    capsule = _capsule(tmp_path)
    output = tmp_path / "output"
    shutil.copytree(capsule, output)
    _plant(tmp_path, capsule / "capsule.yaml", kind)
    with pytest.raises(CapsuleEntryError):
        CapsuleMigrator()._write_migration_edge(capsule, output)


@KINDS
def test_schema_migration_reads_no_planted_manifest(
    tmp_path: Path, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli import migrate_schema

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / "manifest.json", kind, json.dumps({"schema_version": CANARY}))
    monkeypatch.setattr(migrate_schema, "find_capsule_links", lambda _root: [])
    result = migrate_schema.migrate_capsule(capsule, dry_run=True, backup=False)
    assert result.failed
    assert CANARY not in f"{result.result} {result.old_version}"


def test_schema_migration_backs_up_no_planted_event_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli import migrate_schema

    capsule = _capsule(tmp_path)
    (capsule / "model-calls.jsonl").unlink()
    (capsule / "manifest.json").write_text("{}")
    _plant(tmp_path, capsule / "event_log.jsonl", "link")
    monkeypatch.setattr(migrate_schema, "find_capsule_links", lambda _root: [])
    result = migrate_schema.migrate_capsule(capsule, dry_run=False, backup=True)
    assert result.failed
    for backup in capsule.glob("*.bak"):
        assert CANARY.encode() not in backup.read_bytes()


def test_schema_migration_keeps_backups(tmp_path: Path) -> None:
    from novafabric.cli import migrate_schema

    capsule = _capsule(tmp_path)
    (capsule / "model-calls.jsonl").unlink()
    (capsule / "manifest.json").write_text('{"a": 1}')
    (capsule / "event_log.jsonl").write_text('{"n": 1}\n')
    (capsule / "event_log.jsonl").chmod(0o640)
    result = migrate_schema.migrate_capsule(capsule, dry_run=False, backup=True)
    assert not result.failed, result.result
    log = capsule / "event_log.jsonl.v0.bak"
    assert log.read_text() == '{"n": 1}\n'
    assert log.stat().st_mode & 0o777 == 0o640
    assert (capsule / "manifest.json.v0.bak").read_text() == '{"a": 1}'


# -- command-line readers --------------------------------------------------------


def _science(capsule: Path) -> object:
    from novafabric.cli import science

    return science._read_manifest(capsule)


def _provenance(capsule: Path) -> object:
    from novafabric.cli import provenance

    return provenance._read_manifest(capsule)


def _embodied(capsule: Path) -> object:
    from novafabric.cli import embodied

    return embodied._load_manifest(str(capsule))


def _model(capsule: Path) -> object:
    from novafabric.cli import model

    return model._load_manifest(str(capsule))


def _safety(capsule: Path) -> object:
    from novafabric.cli import frontier_safety

    return frontier_safety._load_facet(str(capsule))


@KINDS
@pytest.mark.parametrize("read", [_science, _provenance, _embodied, _model, _safety])
def test_a_command_refuses_a_planted_manifest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    read: Callable[[Path], object],
) -> None:
    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / "capsule.yaml", kind, f"run_id: {CANARY}\n")
    with pytest.raises(typer.Exit):
        read(capsule)
    said = capsys.readouterr()
    assert CANARY not in said.out + said.err


@KINDS
def test_memory_events_are_not_read_from_a_planted_file(tmp_path: Path, kind: str) -> None:
    from novafabric.cli import memory

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / memory.MEMORY_EVENTS_FILE, kind)
    with pytest.raises(typer.Exit):
        memory._load_events(capsule)


# -- personal data, imports and finance exports --------------------------------


@KINDS
@pytest.mark.parametrize("rel", ["capsule.yaml", "model-calls.jsonl", "outputs/answer.txt"])
def test_envelope_rendering_refuses_a_planted_file(tmp_path: Path, kind: str, rel: str) -> None:
    from novafabric.pii.envelope import read_capsule_file

    capsule = _capsule(tmp_path)
    _plant(tmp_path, capsule / rel, kind, f"note: {CANARY}\n")
    with pytest.raises(CapsuleEntryError):
        read_capsule_file(capsule, rel, keyring=None, run_id=RUN)


@KINDS
def test_pii_status_refuses_a_planted_redaction_manifest(tmp_path: Path, kind: str) -> None:
    from novafabric.pii import status

    # The file outside must not be in the store that is scanned.
    store = tmp_path / "store"
    capsule = _capsule(store)
    planted = capsule / status._MANIFEST_FILENAME
    _plant(tmp_path, planted, kind, json.dumps({"capsule_id": "other-id"}))
    with pytest.raises(status.ManifestInvalidError):
        status._load_manifest(planted)
    with pytest.raises(status.CapsuleNotFoundError):
        status._resolve_capsule("other-id", store)


def test_an_import_record_is_not_read_through_a_link(tmp_path: Path) -> None:
    from novafabric.eval import inspect_interop

    capsule = _capsule(tmp_path)
    record = capsule / inspect_interop.IMPORT_RECORD_PATH
    _plant(tmp_path, record, "link", json.dumps({"note": CANARY}))
    assert inspect_interop._read_import_record(capsule) == {}


def test_an_input_is_not_hashed_through_a_linked_directory(tmp_path: Path) -> None:
    from novafabric.compliance.export.finance._sealed_read import (
        CorruptCapsuleError,
        hash_regular_file,
    )

    capsule = _capsule(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "data.csv").write_text(CANARY)
    (capsule / "inputs" / "sub").symlink_to(outside, target_is_directory=True)
    with pytest.raises(CorruptCapsuleError):
        hash_regular_file(capsule, "inputs/sub/data.csv", "input file")


def test_hashing_an_input_gives_its_digest(tmp_path: Path) -> None:
    from novafabric.compliance.export.finance._sealed_read import hash_regular_file

    capsule = _capsule(tmp_path)
    (capsule / "inputs" / "data.csv").write_bytes(b"a,b\n")
    expected = "sha256:" + hashlib.sha256(b"a,b\n").hexdigest()
    assert hash_regular_file(capsule, "inputs/data.csv", "input file") == (expected, 4)


def test_a_finance_read_stays_in_the_held_directory(tmp_path: Path) -> None:
    from novafabric.compliance.export.finance._sealed_read import read_sealed

    capsule = _capsule(tmp_path)
    other = tmp_path / "other"
    shutil.copytree(capsule, other)
    (other / "model-calls.jsonl").write_text(CANARY)
    with capsule_roots_held(capsule, tell_outer=False):
        capsule.rename(tmp_path / "moved")
        other.rename(capsule)
        with pytest.raises(CapsuleEntryError):
            read_sealed(capsule, "model-calls.jsonl", 1024, "model-calls stream", {})
