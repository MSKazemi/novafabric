"""Tests for ``nova migrate-schema`` command.

Covers:
- dry-run: prints what would change without writing any files
- backup: creates .v0.bak copies before overwriting originals
- schema_version added when absent
- event_log.jsonl renamed to model-calls.jsonl
- already-v1 capsule is skipped (not re-migrated)
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cli.migrate_schema import migrate_capsule, migrate_capsule_dir

runner = CliRunner()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_capsule(
    parent: Path,
    name: str,
    *,
    schema_version: str | None = None,
    with_event_log: bool = False,
    with_model_calls: bool = False,
) -> Path:
    """Create a minimal capsule directory under *parent*."""
    cap = parent / name
    cap.mkdir(parents=True)
    manifest: dict = {
        "run_id": "01HXYZ1234567890123456789A",
        "status": "success",
    }
    if schema_version is not None:
        manifest["schema_version"] = schema_version
    (cap / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    if with_event_log:
        (cap / "event_log.jsonl").write_text("{}\n", encoding="utf-8")
    if with_model_calls:
        (cap / "model-calls.jsonl").write_text("{}\n", encoding="utf-8")
    return cap


# ---------------------------------------------------------------------------
# 1. dry-run: prints changes without writing
# ---------------------------------------------------------------------------


class TestDryRun:
    def test_dry_run_does_not_write(self, tmp_path: Path) -> None:
        """--dry-run must not modify any file on disk."""
        cap = _make_capsule(tmp_path, "cap-001", with_event_log=True)
        manifest_before = (cap / "manifest.json").read_text()

        result = runner.invoke(
            app,
            ["migrate-schema", "--capsule-dir", str(tmp_path), "--dry-run"],
        )

        assert result.exit_code == 0, result.output
        # manifest.json unchanged
        assert (cap / "manifest.json").read_text() == manifest_before
        # event_log.jsonl still present (not renamed)
        assert (cap / "event_log.jsonl").exists()
        assert not (cap / "model-calls.jsonl").exists()

    def test_dry_run_output_contains_would_migrate(self, tmp_path: Path) -> None:
        """--dry-run output must mention that a migration would occur."""
        _make_capsule(tmp_path, "cap-dry")
        result = runner.invoke(
            app,
            ["migrate-schema", "--capsule-dir", str(tmp_path), "--dry-run"],
        )
        assert result.exit_code == 0, result.output
        assert "would migrate" in result.output.lower() or "dry" in result.output.lower()


# ---------------------------------------------------------------------------
# 2. backup: creates .v0.bak files
# ---------------------------------------------------------------------------


class TestBackup:
    def test_backup_creates_manifest_bak(self, tmp_path: Path) -> None:
        """--backup must create manifest.json.v0.bak before overwriting."""
        _make_capsule(tmp_path, "cap-bak")
        result = runner.invoke(
            app,
            ["migrate-schema", "--capsule-dir", str(tmp_path), "--backup"],
        )
        assert result.exit_code == 0, result.output
        bak = tmp_path / "cap-bak" / "manifest.json.v0.bak"
        assert bak.exists(), "Expected manifest.json.v0.bak to be created"

    def test_backup_creates_event_log_bak(self, tmp_path: Path) -> None:
        """--backup must create event_log.jsonl.v0.bak when renaming."""
        _make_capsule(tmp_path, "cap-event-bak", with_event_log=True)
        result = runner.invoke(
            app,
            ["migrate-schema", "--capsule-dir", str(tmp_path), "--backup"],
        )
        assert result.exit_code == 0, result.output
        bak = tmp_path / "cap-event-bak" / "event_log.jsonl.v0.bak"
        assert bak.exists(), "Expected event_log.jsonl.v0.bak to be created"


# ---------------------------------------------------------------------------
# 3. schema_version added
# ---------------------------------------------------------------------------


class TestSchemaVersionAdded:
    def test_schema_version_absent_gets_set(self, tmp_path: Path) -> None:
        """manifest.json without schema_version must get schema_version=1.0.0."""
        cap = _make_capsule(tmp_path, "cap-no-ver")
        result = runner.invoke(
            app, ["migrate-schema", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code == 0, result.output
        manifest = json.loads((cap / "manifest.json").read_text())
        assert manifest["schema_version"] == "1.0.0"

    def test_schema_version_zero_gets_updated(self, tmp_path: Path) -> None:
        """manifest.json with schema_version=0.1.0 must be upgraded to 1.0.0."""
        cap = _make_capsule(tmp_path, "cap-v0", schema_version="0.1.0")
        runner.invoke(app, ["migrate-schema", "--capsule-dir", str(tmp_path)])
        manifest = json.loads((cap / "manifest.json").read_text())
        assert manifest["schema_version"] == "1.0.0"

    def test_format_version_added_to_top_level(self, tmp_path: Path) -> None:
        """format_version key must be added when absent."""
        cap = _make_capsule(tmp_path, "cap-fv")
        runner.invoke(app, ["migrate-schema", "--capsule-dir", str(tmp_path)])
        manifest = json.loads((cap / "manifest.json").read_text())
        assert manifest.get("format_version") == "1"


# ---------------------------------------------------------------------------
# 4. event_log.jsonl renamed
# ---------------------------------------------------------------------------


class TestEventLogRenamed:
    def test_event_log_renamed_to_model_calls(self, tmp_path: Path) -> None:
        """event_log.jsonl must be renamed to model-calls.jsonl."""
        _make_capsule(tmp_path, "cap-rename", with_event_log=True)
        result = runner.invoke(
            app, ["migrate-schema", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code == 0, result.output
        assert (tmp_path / "cap-rename" / "model-calls.jsonl").exists()
        assert not (tmp_path / "cap-rename" / "event_log.jsonl").exists()

    def test_event_log_not_renamed_if_model_calls_exists(self, tmp_path: Path) -> None:
        """Do not rename event_log.jsonl if model-calls.jsonl already exists."""
        _make_capsule(
            tmp_path, "cap-both", with_event_log=True, with_model_calls=True
        )
        runner.invoke(app, ["migrate-schema", "--capsule-dir", str(tmp_path)])
        # both files should still be present (no accidental delete / overwrite)
        assert (tmp_path / "cap-both" / "event_log.jsonl").exists()
        assert (tmp_path / "cap-both" / "model-calls.jsonl").exists()


# ---------------------------------------------------------------------------
# 5. already-v1 capsule skipped
# ---------------------------------------------------------------------------


class TestAlreadyV1Skipped:
    def test_v1_capsule_not_modified(self, tmp_path: Path) -> None:
        """A capsule already at schema_version 1.0.0 must not be touched."""
        cap = _make_capsule(tmp_path, "cap-v1", schema_version="1.0.0")
        manifest_before = (cap / "manifest.json").read_text()

        result = runner.invoke(
            app, ["migrate-schema", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code == 0, result.output
        assert (cap / "manifest.json").read_text() == manifest_before

    def test_v1_capsule_reported_as_skipped(self, tmp_path: Path) -> None:
        """The output table must show 'skip' / 'already v1' for v1 capsules."""
        _make_capsule(tmp_path, "cap-v1-skip", schema_version="1.0.0")
        result = runner.invoke(
            app, ["migrate-schema", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code == 0, result.output
        assert "already v1" in result.output

    def test_mixed_capsules_only_v0_migrated(self, tmp_path: Path) -> None:
        """Only v0 capsules are migrated; v1 capsules are left untouched."""
        cap_v0 = _make_capsule(tmp_path, "cap-mixed-v0")
        cap_v1 = _make_capsule(tmp_path, "cap-mixed-v1", schema_version="1.0.0")
        manifest_v1_before = (cap_v1 / "manifest.json").read_text()

        result = runner.invoke(
            app, ["migrate-schema", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code == 0, result.output

        # v0 was migrated
        manifest_v0 = json.loads((cap_v0 / "manifest.json").read_text())
        assert manifest_v0["schema_version"] == "1.0.0"

        # v1 unchanged
        assert (cap_v1 / "manifest.json").read_text() == manifest_v1_before


# ---------------------------------------------------------------------------
# 6. Empty directory (no capsules found)
# ---------------------------------------------------------------------------


class TestEmptyDir:
    def test_empty_capsule_dir_exits_zero(self, tmp_path: Path) -> None:
        """An empty capsule directory should exit 0 with no errors."""
        result = runner.invoke(
            app, ["migrate-schema", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code == 0, result.output

    def test_nonexistent_capsule_dir_is_an_error(self, tmp_path: Path) -> None:
        """A named capsule directory that does not exist is an error, not a success."""
        result = runner.invoke(
            app,
            ["migrate-schema", "--capsule-dir", str(tmp_path / "does-not-exist")],
        )
        assert result.exit_code == 2, result.output


# ---------------------------------------------------------------------------
# Unit-level tests for migrate_capsule() helper
# ---------------------------------------------------------------------------


class TestMigrateCapsuleUnit:
    def test_skips_directory_without_manifest(self, tmp_path: Path) -> None:
        cap = tmp_path / "cap-no-manifest"
        cap.mkdir()
        result = migrate_capsule(cap, dry_run=False, backup=False)
        assert result.action == "skip"
        assert "no manifest.json" in result.result

    def test_returns_error_on_invalid_json(self, tmp_path: Path) -> None:
        cap = tmp_path / "cap-bad-json"
        cap.mkdir()
        (cap / "manifest.json").write_text("{invalid}", encoding="utf-8")
        result = migrate_capsule(cap, dry_run=False, backup=False)
        assert result.failed
        assert "invalid JSON" in result.result

    def test_migrate_capsule_dir_empty(self, tmp_path: Path) -> None:
        report = migrate_capsule_dir(tmp_path, dry_run=False, backup=False)
        assert report.results == []

    def test_migrate_capsule_dir_nonexistent(self, tmp_path: Path) -> None:
        report = migrate_capsule_dir(tmp_path / "ghost", dry_run=False, backup=False)
        assert report.results == []


# ---------------------------------------------------------------------------
# L10: the --help examples must be commands the CLI accepts
# ---------------------------------------------------------------------------


def _help_examples() -> list[str]:
    """Argument strings of every ``nova migrate-schema …`` line in its own --help."""
    import shlex

    result = runner.invoke(app, ["migrate-schema", "--help"], terminal_width=200)
    examples = []
    for line in result.output.splitlines():
        text = line.strip(" │")
        if text.startswith("nova migrate-schema"):
            examples.append(" ".join(shlex.split(text)[2:]))
    return examples


def test_help_examples_parse_and_run(tmp_path: Path, monkeypatch) -> None:
    import shlex

    monkeypatch.chdir(tmp_path)
    (tmp_path / "capsules").mkdir()
    examples = _help_examples()
    assert len(examples) >= 2, examples
    for args in examples:
        result = runner.invoke(app, ["migrate-schema", *shlex.split(args)])
        assert isinstance(result.exception, SystemExit) or result.exception is None, args
        assert result.exit_code == 0, f"example `nova migrate-schema {args}`: {result.output}"
        assert "capsules" in result.output


# ── review cli-b-21: a failed capsule is not counted as migrated ──────────────


def test_a_failed_capsule_is_not_counted_as_migrated(tmp_path: Path) -> None:
    from novafabric.cli.main import app

    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.json").write_text("{not json")
    result = runner.invoke(app, ["migrate-schema", "--capsule-dir", str(tmp_path)])
    assert result.exit_code == 1, result.output
    assert "Migrated: 0" in result.output and "Failed: 1" in result.output


@pytest.mark.parametrize("broken", ["not-utf8", "directory"])
def test_unreadable_manifest_fails_one_capsule_not_the_batch(tmp_path: Path, broken: str) -> None:
    bad = tmp_path / "a-bad"
    bad.mkdir()
    if broken == "not-utf8":
        (bad / "manifest.json").write_bytes(b"\xff")
    else:
        (bad / "manifest.json").mkdir()
    good = _make_capsule(tmp_path, "b-good")

    report = migrate_capsule_dir(tmp_path, dry_run=False, backup=False)

    assert [r.failed for r in report.results] == [True, False]
    assert json.loads((good / "manifest.json").read_text())["schema_version"] == "1.0.0"


@pytest.mark.parametrize("backup", [False, True])
@pytest.mark.parametrize(
    "failing",
    ["pathlib.Path.rename", "novafabric.cli.migrate_schema.fsync_dir",
     "novafabric.cli.migrate_schema.atomic_write_bytes"],
)
def test_a_rerun_finishes_a_migration_that_failed_part_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str, backup: bool
) -> None:
    cap = _make_capsule(tmp_path, "cap", with_event_log=True)

    def disk_error(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk error")

    with monkeypatch.context() as patched:
        patched.setattr(failing, disk_error)
        assert migrate_capsule(cap, dry_run=False, backup=backup).failed

    assert not migrate_capsule(cap, dry_run=False, backup=backup).failed
    assert (cap / "model-calls.jsonl").read_text() == "{}\n"
    assert not (cap / "event_log.jsonl").exists()
    assert json.loads((cap / "manifest.json").read_text())["schema_version"] == "1.0.0"


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_capsule_stranded_at_v1_gets_its_legacy_log_renamed(
    tmp_path: Path, dry_run: bool
) -> None:
    cap = _make_capsule(tmp_path, "cap", schema_version="1.0.0", with_event_log=True)
    manifest = (cap / "manifest.json").read_bytes()

    result = migrate_capsule(cap, dry_run=dry_run, backup=False)

    assert not result.failed
    assert result.action != "skip"
    assert (cap / "model-calls.jsonl").exists() is not dry_run
    assert (cap / "event_log.jsonl").exists() is dry_run
    assert (cap / "manifest.json").read_bytes() == manifest


@pytest.mark.parametrize("keep", ["model-calls.jsonl", ".seal"])
def test_a_v1_capsule_with_a_target_or_a_seal_is_left_alone(tmp_path: Path, keep: str) -> None:
    cap = _make_capsule(tmp_path, "cap", schema_version="1.0.0", with_event_log=True)
    if keep == ".seal":
        (cap / keep).mkdir()
    else:
        (cap / keep).write_text('{"kept": 1}\n')

    assert migrate_capsule(cap, dry_run=False, backup=False).action == "skip"

    assert (cap / "event_log.jsonl").read_text() == "{}\n"
    if keep != ".seal":
        assert (cap / keep).read_text() == '{"kept": 1}\n'


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("with_capsule_yaml", [False, True])
def test_a_sealed_v0_capsule_is_reported_failed_and_left_unchanged(
    tmp_path: Path, with_capsule_yaml: bool
) -> None:
    cap = _make_capsule(tmp_path, "cap", with_event_log=True)
    (cap / ".seal").mkdir()
    if with_capsule_yaml:
        (cap / "capsule.yaml").write_text("schema_version: 0.1.0\n")
    before = _tree(cap)

    result = migrate_capsule(cap, dry_run=False, backup=True)

    assert result.failed
    assert "sealed" in result.result
    # `nova migrate` only reads a capsule.yaml capsule, so it is only suggested for one.
    assert ("nova migrate " in result.result) is with_capsule_yaml
    assert _tree(cap) == before


def test_dry_run_does_not_promise_to_migrate_a_sealed_capsule(tmp_path: Path) -> None:
    cap = _make_capsule(tmp_path, "cap", with_event_log=True)
    (cap / ".seal").mkdir()
    before = _tree(cap)

    result = runner.invoke(app, ["migrate-schema", "--capsule-dir", str(tmp_path), "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "0 capsule(s) would be migrated" in " ".join(result.output.split())
    assert _tree(cap) == before


@pytest.mark.parametrize("version", ["0.[/]", "0.[red]", 1], ids=["close-tag", "open-tag", "int"])
def test_report_prints_names_and_versions_as_written(tmp_path: Path, version: object) -> None:
    root = tmp_path / "[bold]root"
    cap = root / "[red]cap"
    cap.mkdir(parents=True)
    (cap / "manifest.json").write_text(json.dumps({"schema_version": version}))

    result = runner.invoke(
        app,
        ["migrate-schema", "--capsule-dir", str(root), "--dry-run"],
        env={"COLUMNS": "300"},
    )

    assert result.exit_code == 0, repr(result.exception)
    assert "[bold]root" in result.output.replace("\n", "")
    assert "[red]cap" in result.output
    assert str(version) in result.output
    if version != 1:
        assert "[dry-run]" in result.output
