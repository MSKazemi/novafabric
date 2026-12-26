"""Tests for nova migrate (capsule format v0.1.0 → v1.0.0, ADR-0034 §6)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from _help_assert import assert_flag_in_help
from typer.testing import CliRunner

from novafabric.capsule_migration._converter import (
    SOURCE_VERSION,
    TARGET_VERSION,
    CapsuleMigrationError,
    CapsuleMigrator,
)
from novafabric.capture.secrets import recompute_chain_hash
from novafabric.cli.main import app

_EXAMPLE = Path(__file__).parent.parent / "examples" / "capsules" / "minimal-run"

runner = CliRunner()


@pytest.fixture()
def src(tmp_path: Path) -> Path:
    """Copy the minimal-run example capsule to tmp_path/source."""
    dest = tmp_path / "source"
    shutil.copytree(_EXAMPLE, dest)
    return dest


# ── Success cases ─────────────────────────────────────────────────────────────


def test_migrate_bumps_capsule_yaml(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)
    data = yaml.safe_load((out / "capsule.yaml").read_text())
    assert data["schema_version"] == TARGET_VERSION


def test_migrate_bumps_env_lock(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)
    data = yaml.safe_load((out / "env.lock").read_text())
    assert data["schema_version"] == TARGET_VERSION


def test_migrate_bumps_redaction_proof(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)
    data = json.loads((out / "redaction-proof.json").read_text())
    assert data["schema_version"] == TARGET_VERSION


def _chained(proof: dict) -> bool:
    return recompute_chain_hash(proof)["chain_hash"] == proof.get("chain_hash")


def test_migrate_rechains_a_redaction_proof_that_checked_out(src: Path, tmp_path: Path) -> None:
    before = json.loads((src / "redaction-proof.json").read_text())
    assert _chained(before)
    out = tmp_path / "out"
    result = CapsuleMigrator().migrate(source=src, output=out)

    after = json.loads((out / "redaction-proof.json").read_text())
    assert _chained(after)
    # Only the version and the hash over it change: the scan record is the source's.
    assert {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)} == {
        "schema_version",
        "chain_hash",
    }
    assert "redaction-proof.json" in result.files_updated
    assert result.warning is None


def _edit_proof(proof: Path) -> None:
    record = json.loads(proof.read_text())
    record["bytes_redacted"] += 1
    proof.write_text(json.dumps(record))


def _drop_chain_hash(proof: Path) -> None:
    record = json.loads(proof.read_text())
    del record["chain_hash"]
    proof.write_text(json.dumps(record))


def _repeat_a_key(proof: Path) -> None:
    # The hash still checks out on the last value; a rewrite would drop the first.
    proof.write_text('{"findings_count": null, ' + proof.read_text().lstrip()[1:])


def _sign_proof(proof: Path) -> None:
    # A signature is over chain_hash, so a new hash would break it.
    record = json.loads(proof.read_text())
    record["signature"] = {"signer_identity": "someone", "signed_at": "2026-01-01T00:00:00Z"}
    proof.write_text(json.dumps(recompute_chain_hash(record)))


@pytest.mark.parametrize("alter", [_edit_proof, _drop_chain_hash, _repeat_a_key, _sign_proof])
def test_migrate_leaves_a_proof_it_cannot_rechain_as_it_is(
    src: Path, tmp_path: Path, alter: Callable[[Path], None]
) -> None:
    alter(src / "redaction-proof.json")
    out = tmp_path / "out"
    result = CapsuleMigrator().migrate(source=src, output=out)

    kept = (out / "redaction-proof.json").read_bytes()
    assert kept == (src / "redaction-proof.json").read_bytes()
    assert "redaction-proof.json" not in result.files_updated
    assert result.warning is not None and "redaction-proof.json" in result.warning
    # The rest of the capsule is still migrated.
    assert yaml.safe_load((out / "capsule.yaml").read_text())["schema_version"] == TARGET_VERSION


def test_migrate_warns_of_both_a_seal_and_a_kept_proof(src: Path, tmp_path: Path) -> None:
    _edit_proof(src / "redaction-proof.json")
    (src / ".seal").mkdir()
    (src / ".seal" / "manifest.dsse").write_text("{}")
    warning = CapsuleMigrator().migrate(source=src, output=tmp_path / "out").warning

    assert warning is not None
    assert "sealed" in warning and "redaction-proof.json" in warning


def test_migrate_bumps_replay_yaml(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)
    data = yaml.safe_load((out / "replay.yaml").read_text())
    assert data["schema_version"] == TARGET_VERSION


def test_migrate_does_not_modify_source(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)
    data = yaml.safe_load((src / "capsule.yaml").read_text())
    assert data["schema_version"] == SOURCE_VERSION


def test_migrate_adds_lineage_edge(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = CapsuleMigrator().migrate(source=src, output=out)

    lineage_path = out / "lineage.jsonl"
    assert lineage_path.exists()
    edges = [
        json.loads(line) for line in lineage_path.read_text().splitlines() if line.strip()
    ]
    migration_edges = [e for e in edges if e.get("edge_type") == "migration_source"]
    assert len(migration_edges) == 1
    edge = migration_edges[0]
    assert edge["edge_id"] == result.lineage_edge_id
    assert edge["facets"]["from_schema_version"] == SOURCE_VERSION
    assert edge["source"]["schema_version"] == SOURCE_VERSION
    assert edge["target"]["schema_version"] == TARGET_VERSION
    assert edge["confidence"] == "declared"


def test_migrated_capsule_lineage_validates_against_the_in_force_schema(
    src: Path, tmp_path: Path
) -> None:
    """Every lineage.jsonl record of a migrated capsule passes the packaged lineage schema.

    The packaged schema is what ``nova validate`` and ``nova lineage import`` check;
    the migration edge used to fail it on edge_type, both endpoint kinds and
    confidence, so every migrated capsule failed ``nova validate``.
    """
    import jsonschema  # type: ignore[import-untyped]  # noqa: PLC0415

    from novafabric.lineage._importer import _edge_schema, _validate_edge_record  # noqa: PLC0415

    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)

    records = [
        json.loads(line)
        for line in (out / "lineage.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert any(r["edge_type"] == "migration_source" for r in records)
    validator = jsonschema.Draft202012Validator(_edge_schema())
    problems = [
        f"line {i}: {'/'.join(map(str, e.absolute_path))}: {e.message}"
        for i, record in enumerate(records, 1)
        for e in validator.iter_errors(record)
    ]
    assert problems == []
    for record in records:
        _validate_edge_record(record)  # the importer's own check: raises on failure


def test_migration_edge_identifies_the_source_by_run_and_digest_not_path(
    src: Path, tmp_path: Path
) -> None:
    """No operator filesystem path is written into the migrated capsule's evidence."""
    from novafabric._hashutil import sha256_file_prefixed  # noqa: PLC0415

    source_digest = sha256_file_prefixed(src / "capsule.yaml")
    run_id = yaml.safe_load((src / "capsule.yaml").read_text())["run_id"]
    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)

    text = (out / "lineage.jsonl").read_text()
    assert str(src.resolve()) not in text
    assert str(out.resolve()) not in text
    edge = next(
        json.loads(line) for line in text.splitlines()
        if line.strip() and json.loads(line)["edge_type"] == "migration_source"
    )
    assert edge["schema_version"] == TARGET_VERSION
    assert edge["source"] == {
        "kind": "run", "run_id": run_id, "schema_version": SOURCE_VERSION,
    }
    assert edge["target"] == {
        "kind": "run", "run_id": run_id, "schema_version": TARGET_VERSION,
    }
    assert edge["facets"]["source_capsule_sha256"] == source_digest


def test_migrate_sets_lineage_ref_when_missing(src: Path, tmp_path: Path) -> None:
    # Confirm source doesn't have lineage_ref
    capsule_data = yaml.safe_load((src / "capsule.yaml").read_text())
    assert "lineage_ref" not in capsule_data

    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)

    out_data = yaml.safe_load((out / "capsule.yaml").read_text())
    assert out_data.get("lineage_ref") == "lineage.jsonl"


def test_migrate_returns_files_updated(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = CapsuleMigrator().migrate(source=src, output=out)
    assert "capsule.yaml" in result.files_updated
    assert "redaction-proof.json" in result.files_updated
    assert "replay.yaml" in result.files_updated
    assert "env.lock" in result.files_updated


def test_migrate_bumps_jsonl_records_with_schema_version(src: Path, tmp_path: Path) -> None:
    # Inject a JSONL record with schema_version into model-calls.jsonl
    record = {"schema_version": SOURCE_VERSION, "call_id": "test-01", "model": "test"}
    (src / "model-calls.jsonl").write_text(json.dumps(record, separators=(",", ":")) + "\n")

    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)

    lines = [ln for ln in (out / "model-calls.jsonl").read_text().splitlines() if ln.strip()]
    assert len(lines) == 1
    bumped = json.loads(lines[0])
    assert bumped["schema_version"] == TARGET_VERSION
    assert bumped["call_id"] == "test-01"


def test_migrate_skips_jsonl_records_without_schema_version(src: Path, tmp_path: Path) -> None:
    record = {"span_id": "abc", "name": "test-span"}
    (src / "trace.jsonl").write_text(json.dumps(record) + "\n")

    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)

    lines = [ln for ln in (out / "trace.jsonl").read_text().splitlines() if ln.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["span_id"] == "abc"
    assert "schema_version" not in json.loads(lines[0])


# ── Error cases ───────────────────────────────────────────────────────────────


def test_migrate_error_source_not_found(tmp_path: Path) -> None:
    with pytest.raises(CapsuleMigrationError) as exc_info:
        CapsuleMigrator().migrate(source=tmp_path / "nope", output=tmp_path / "out")
    err = exc_info.value
    assert "not found" in str(err).lower()
    assert err.spec_section == "ADR-0034 §6"


def test_migrate_error_source_is_file(tmp_path: Path) -> None:
    f = tmp_path / "notadir"
    f.write_text("data")
    with pytest.raises(CapsuleMigrationError) as exc_info:
        CapsuleMigrator().migrate(source=f, output=tmp_path / "out")
    assert "directory" in str(exc_info.value).lower()


def test_migrate_error_no_capsule_yaml(tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "other.txt").write_text("x")
    with pytest.raises(CapsuleMigrationError) as exc_info:
        CapsuleMigrator().migrate(source=bad, output=tmp_path / "out")
    err = exc_info.value
    assert "capsule.yaml" in str(err)
    assert err.field == "capsule.yaml"


def test_migrate_error_output_already_exists(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(CapsuleMigrationError) as exc_info:
        CapsuleMigrator().migrate(source=src, output=out)
    assert "already exists" in str(exc_info.value)


def test_migrate_error_already_v1(src: Path, tmp_path: Path) -> None:
    cap = src / "capsule.yaml"
    data = yaml.safe_load(cap.read_text())
    data["schema_version"] = TARGET_VERSION
    with open(cap, "w") as f:
        yaml.safe_dump(data, f, sort_keys=False)

    with pytest.raises(CapsuleMigrationError) as exc_info:
        CapsuleMigrator().migrate(source=src, output=tmp_path / "out")
    assert "already at" in str(exc_info.value)


def test_migrate_error_unsupported_version(src: Path, tmp_path: Path) -> None:
    cap = src / "capsule.yaml"
    data = yaml.safe_load(cap.read_text())
    data["schema_version"] = "0.2.0"
    with open(cap, "w") as f:
        yaml.safe_dump(data, f, sort_keys=False)

    with pytest.raises(CapsuleMigrationError) as exc_info:
        CapsuleMigrator().migrate(source=src, output=tmp_path / "out")
    assert "Unsupported" in str(exc_info.value)
    assert exc_info.value.field == "capsule.yaml/schema_version"


def test_migrate_refuses_a_later_0_1_x(src: Path, tmp_path: Path) -> None:
    """Review storage-backup-06: 0.1.3 passed the 0.1.x check, nothing was bumped
    (only 0.1.0 is), and a 0.1.0 -> 1.0.0 edge still reported a completed migration."""
    cap = src / "capsule.yaml"
    data = yaml.safe_load(cap.read_text())
    data["schema_version"] = "0.1.3"
    with open(cap, "w") as f:
        yaml.safe_dump(data, f, sort_keys=False)

    with pytest.raises(CapsuleMigrationError, match="0.1.3"):
        CapsuleMigrator().migrate(source=src, output=tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_migration_error_as_dict_all_fields() -> None:
    err = CapsuleMigrationError(
        "something failed",
        field="capsule.yaml/schema_version",
        rule="must be 0.1.x",
        spec_section="ADR-0034 §6",
    )
    d = err.as_dict()
    assert d["error"] == "something failed"
    assert d["field"] == "capsule.yaml/schema_version"
    assert d["rule"] == "must be 0.1.x"
    assert d["spec_section"] == "ADR-0034 §6"


def test_migration_error_as_dict_minimal() -> None:
    err = CapsuleMigrationError("bare error")
    d = err.as_dict()
    assert d["error"] == "bare error"
    assert "field" not in d
    assert "rule" not in d
    assert "spec_section" not in d


# ── CLI smoke tests ───────────────────────────────────────────────────────────


def test_cli_migrate_help() -> None:
    result = runner.invoke(app, ["migrate", "--help"])
    assert result.exit_code == 0
    # Only 0.1.0 is accepted (0.1.3 is refused, see the storage-backup-06 test
    # above), so the help must name that version, not a "0.1.x" range.
    assert "0.1.0" in result.output
    assert "0.1.x" not in result.output
    assert_flag_in_help(result, "--output")


def test_cli_migrate_success(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = runner.invoke(app, ["migrate", str(src), "--output", str(out)])
    assert result.exit_code == 0
    assert "Migrated" in result.output
    data = yaml.safe_load((out / "capsule.yaml").read_text())
    assert data["schema_version"] == TARGET_VERSION


def test_cli_migrate_error_exit_code(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["migrate", str(tmp_path / "nope"), "--output", str(tmp_path / "out")]
    )
    assert result.exit_code == 1
    assert "Error" in result.output


def test_cli_migrate_help_example_runs(src: Path, tmp_path: Path) -> None:
    """Review cli-b-18: the --help example passed OUTPUT positionally, but it is the
    required --output/-o option, so the example failed with "Missing option"."""
    import re
    import shlex

    help_text = runner.invoke(app, ["migrate", "--help"]).output
    (example,) = [ln.strip() for ln in help_text.splitlines() if ln.strip().startswith("nova migrate ")]
    argv = shlex.split(example)[1:]
    # Substitute the placeholder paths with a real source and a fresh output.
    argv = [str(src) if a.startswith("path/to/old") else a for a in argv]
    argv = [str(tmp_path / "migrated") if a.startswith("path/to/new") else a for a in argv]
    assert re.search(r"\s(-o|--output)\s", f" {' '.join(argv)} ")
    result = runner.invoke(app, argv)
    assert result.exit_code == 0, result.output


# ── Sealed source / output inside source ──────────────────────────────────────


def test_migrate_warns_that_a_sealed_source_yields_an_unverifiable_copy(
    src: Path, tmp_path: Path
) -> None:
    (src / ".seal").mkdir()
    (src / ".seal" / "manifest.dsse").write_text("{}")
    out = tmp_path / "out"
    result = runner.invoke(app, ["migrate", str(src), "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert "source capsule is sealed" in " ".join(result.output.split())


def test_migrate_does_not_warn_for_an_unsealed_source(src: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["migrate", str(src), "--output", str(tmp_path / "out")])
    assert result.exit_code == 0, result.output
    assert "sealed" not in result.output


@pytest.mark.parametrize("relative", ["out", "outputs/out"])
def test_migrate_refuses_an_output_inside_the_source(src: Path, relative: str) -> None:
    before = sorted(p.relative_to(src) for p in src.rglob("*"))
    with pytest.raises(CapsuleMigrationError, match="inside the source"):
        CapsuleMigrator().migrate(source=src, output=src / relative)
    assert sorted(p.relative_to(src) for p in src.rglob("*")) == before


# ── Malformed capsule files ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("capsule.yaml", b"a: [/x]: ["),
        ("capsule.yaml", b"- a\n"),
        ("capsule.yaml", b"\xff\n"),
        ("replay.yaml", b"a: ["),
        ("manifest.json", b"{"),
        ("manifest.json", b"[1]"),
        ("redaction-proof.json", b"\xff"),
    ],
)
def test_migrate_reports_a_malformed_file(
    src: Path, tmp_path: Path, name: str, content: bytes
) -> None:
    (src / name).write_bytes(content)
    out = tmp_path / "out"
    result = runner.invoke(app, ["migrate", str(src), "--output", str(out), "--json-errors"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert json.loads(result.stderr)["field"] == name
    assert not out.exists()
    # The human-readable form must not choke on file content echoed in the error.
    human = runner.invoke(app, ["migrate", str(src), "--output", str(out)])
    assert human.exit_code == 1
    assert isinstance(human.exception, SystemExit), repr(human.exception)


_HUGE_INT = b"1" * 5000
_DEEP = b"[" * 100_000


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("manifest.json", b'{"n": ' + _HUGE_INT + b"}"),
        ("manifest.json", _DEEP),
        ("replay.yaml", b"at: 2026-13-45\n"),
        ("replay.yaml", _DEEP),
    ],
    ids=["json-huge-int", "json-deep", "yaml-bad-date", "yaml-deep"],
)
def test_migrate_reports_a_file_the_parser_gives_up_on(
    src: Path, tmp_path: Path, name: str, content: bytes
) -> None:
    (src / name).write_bytes(content)
    out = tmp_path / "out"
    result = runner.invoke(app, ["migrate", str(src), "--output", str(out), "--json-errors"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert json.loads(result.stderr)["field"] == name
    assert not out.exists()


def test_migrate_json_errors_is_all_that_stderr_holds(src: Path, tmp_path: Path) -> None:
    """A real process: pytest's log capture hides what Python prints without a handler."""
    (src / "replay.yaml").write_bytes(_DEEP)
    command = [sys.executable, "-m", "novafabric.cli.main", "migrate", str(src)]
    result = subprocess.run(
        [*command, "--output", str(tmp_path / "out"), "--json-errors"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert json.loads(result.stderr)["field"] == "replay.yaml"


@pytest.mark.parametrize("line", [b'{"n": ' + _HUGE_INT + b"}", _DEEP], ids=["huge-int", "deep"])
def test_migrate_keeps_a_stream_line_the_parser_gives_up_on(
    src: Path, tmp_path: Path, line: bytes
) -> None:
    (src / "trace.jsonl").write_bytes(line + b"\n")
    out = tmp_path / "out"
    CapsuleMigrator().migrate(source=src, output=out)
    assert (out / "trace.jsonl").read_bytes() == line + b"\n"


def test_migrate_prints_paths_as_written(src: Path, tmp_path: Path) -> None:
    source = tmp_path / "[" / "x]"
    source.parent.mkdir()
    src.rename(source)
    (source / "[red].jsonl").write_text('{"schema_version": "0.1.0"}\n')
    out = tmp_path / "[bold]out"

    result = runner.invoke(app, ["migrate", str(source), "--output", str(out)])

    assert result.exit_code == 0, repr(result.exception)
    printed = result.output.replace("\n", "")
    assert str(source) in printed
    assert str(out) in printed
    assert "[red].jsonl" in printed
