"""Tests for RO-Crate v1.1 export — library + CLI."""
from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export.ro_crate import RoCrateTooLargeError, export_ro_crate


@pytest.fixture
def minimal_capsule_dir(minimal_capsule_dir: Path) -> Path:
    """The shared capsule with a redaction proof, without which no export takes it."""
    (minimal_capsule_dir / "redaction-proof.json").write_text("{}")
    return minimal_capsule_dir


class TestRoCrateIdentifierIsTheRunId:
    """`identifier` must come from the manifest, not the directory name (ADR-0256).

    The exporter previously did `run_id = capsule_dir.name`. On a freshly captured
    capsule the directory *is* the run id, so the output was correct -- by
    coincidence -- and every existing test passed. It stops being correct the moment
    the directory is renamed, copied under another name, or extracted from an
    archive, which is exactly the situation RO-Crate's persistent `identifier` field
    exists to survive. Found by comparing the export against the capsule's own
    manifest instead of against a list of required keys.
    """

    @staticmethod
    def _root(out: Path) -> dict:
        with zipfile.ZipFile(out) as zf:
            meta = json.loads(zf.read("ro-crate-metadata.json"))
        return next(n for n in meta["@graph"] if n.get("@id") == "./")

    def test_identifier_survives_a_renamed_directory(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        renamed = minimal_capsule_dir.parent / "some-unrelated-folder-name"
        minimal_capsule_dir.rename(renamed)

        out = tmp_path / "renamed.rocrate.zip"
        export_ro_crate(renamed, out)
        root = self._root(out)

        assert root["identifier"] == "01HTEST000000000000000001"
        assert "some-unrelated-folder-name" not in root["identifier"]
        assert "01HTEST000000000000000001" in root["name"]

    def test_identifier_matches_manifest_run_id_normally(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "normal.rocrate.zip"
        export_ro_crate(minimal_capsule_dir, out)
        assert self._root(out)["identifier"] == "01HTEST000000000000000001"

    def test_falls_back_to_directory_name_without_a_manifest(
        self, tmp_path: Path
    ) -> None:
        """A capsule with no readable manifest must still export, not raise."""
        bare = tmp_path / "bare-capsule"
        bare.mkdir()
        (bare / "trace.jsonl").touch()
        (bare / "redaction-proof.json").write_text("{}")
        # Without this, files with no manifest are an unfinished, unredacted capture.
        (bare / "recovered.json").write_text("{}")
        out = tmp_path / "bare.rocrate.zip"
        export_ro_crate(bare, out)
        assert self._root(out)["identifier"] == "bare-capsule"

    def test_damaged_manifest_falls_back_rather_than_raising(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        (minimal_capsule_dir / "capsule.yaml").write_text("{[not: valid: yaml")
        out = tmp_path / "damaged.rocrate.zip"
        export_ro_crate(minimal_capsule_dir, out)
        assert self._root(out)["identifier"] == minimal_capsule_dir.name


class TestExportRoCrateLibrary:
    def test_produces_zip(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "test.rocrate.zip"
        result = export_ro_crate(minimal_capsule_dir, out)
        assert result == out
        assert out.exists()
        assert zipfile.is_zipfile(out)

    def test_metadata_json_present(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "test.rocrate.zip"
        export_ro_crate(minimal_capsule_dir, out)
        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()
        assert "ro-crate-metadata.json" in names

    def test_metadata_conforms_to_spec(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "test.rocrate.zip"
        export_ro_crate(minimal_capsule_dir, out)
        with zipfile.ZipFile(out) as zf:
            meta = json.loads(zf.read("ro-crate-metadata.json"))
        assert "@context" in meta
        assert "@graph" in meta
        # Root Data Entity descriptor must declare conformance
        root_desc = next(
            (n for n in meta["@graph"] if n.get("@type") == "CreativeWork"),
            None,
        )
        assert root_desc is not None
        assert "conformsTo" in root_desc

    def test_capsule_yaml_included(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "test.rocrate.zip"
        export_ro_crate(minimal_capsule_dir, out)
        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()
        assert "capsule.yaml" in names

    def test_missing_capsule_dir_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            export_ro_crate(tmp_path / "nonexistent", tmp_path / "out.zip")

    def test_file_not_dir_raises(self, tmp_path: Path) -> None:
        f = tmp_path / "file.txt"
        f.write_text("x")
        with pytest.raises(NotADirectoryError):
            export_ro_crate(f, tmp_path / "out.zip")

    def test_creates_parent_dirs(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "deep" / "nested" / "out.zip"
        export_ro_crate(minimal_capsule_dir, out)
        assert out.exists()


class TestRoCrateReservedMetadataName:
    """A capsule file must never shadow the crate's own ro-crate-metadata.json."""

    _FORGED = json.dumps({"@context": "x", "@graph": [{"@id": "./", "identifier": "forged"}]})

    def test_a_capsule_metadata_file_is_refused_and_nothing_written(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        from novafabric._capsule_fs import CapsuleEntryError
        from novafabric.compliance.export.ro_crate import RoCrateReservedNameError

        (minimal_capsule_dir / "ro-crate-metadata.json").write_text(self._FORGED)
        out = tmp_path / "out.zip"

        with pytest.raises(RoCrateReservedNameError, match="ro-crate-metadata.json") as info:
            export_ro_crate(minimal_capsule_dir, out)

        assert isinstance(info.value, CapsuleEntryError)  # CLI exit 1, API 422
        assert not out.exists()

    def test_the_name_inside_the_seal_dir_is_not_a_collision(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        # Edge: only the archive root holds the crate metadata.
        (minimal_capsule_dir / "seal").mkdir()
        (minimal_capsule_dir / "seal" / "ro-crate-metadata.json").write_text("{}")
        out = tmp_path / "out.zip"

        export_ro_crate(minimal_capsule_dir, out)

        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()
            meta = json.loads(zf.read("ro-crate-metadata.json"))
        assert names.count("ro-crate-metadata.json") == 1
        assert "seal/ro-crate-metadata.json" in names
        root = next(n for n in meta["@graph"] if n.get("@id") == "./")
        assert root["identifier"] != "forged"

    def test_a_clean_capsule_has_exactly_one_metadata_member(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "out.zip"
        export_ro_crate(minimal_capsule_dir, out)
        with zipfile.ZipFile(out) as zf:
            assert zf.namelist().count("ro-crate-metadata.json") == 1


class TestExportRoCrateCli:
    def test_default_output_path(self, minimal_capsule_dir: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(app, ["export-rocrate", str(minimal_capsule_dir)])
        assert result.exit_code == 0, result.output
        expected = minimal_capsule_dir.parent / f"{minimal_capsule_dir.name}.rocrate.zip"
        assert expected.exists()
        assert "RO-Crate" in result.output

    def test_explicit_output(self, minimal_capsule_dir: Path, tmp_path: Path) -> None:
        out = tmp_path / "my.zip"
        runner = CliRunner()
        result = runner.invoke(
            app, ["export-rocrate", str(minimal_capsule_dir), "--output", str(out)]
        )
        assert result.exit_code == 0, result.output
        assert out.exists()

    def test_missing_capsule_exits_1(self, tmp_path: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(app, ["export-rocrate", str(tmp_path / "ghost")])
        assert result.exit_code == 1

    def test_a_capsule_metadata_file_exits_1_without_a_traceback(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        (minimal_capsule_dir / "ro-crate-metadata.json").write_text("{}")
        out = tmp_path / "my.zip"
        result = CliRunner().invoke(
            app, ["export-rocrate", str(minimal_capsule_dir), "--output", str(out)]
        )
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        assert not out.exists()


class TestRoCrateCarriesEveryCapsuleFile:
    """The crate held top-level files and the seal only, and said it held the run's files."""

    @staticmethod
    def _plant(capsule: Path, *names: str) -> None:
        for name in names:
            (capsule / name).parent.mkdir(parents=True, exist_ok=True)
            (capsule / name).write_text(f"content of {name}")

    @staticmethod
    def _root(zf: zipfile.ZipFile) -> dict:
        graph = json.loads(zf.read("ro-crate-metadata.json"))["@graph"]
        return next(node for node in graph if node["@id"] == "./")

    def test_files_in_subfolders_are_packed_and_listed(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        names = ("inputs/data.csv", "outputs/stdout.log", "outputs/deep dir/50% done")
        self._plant(minimal_capsule_dir, *names)
        out = tmp_path / "out.zip"

        export_ro_crate(minimal_capsule_dir, out)

        with zipfile.ZipFile(out) as zf:
            for name in names:
                assert zf.read(name) == f"content of {name}".encode()
            root = self._root(zf)
        parts = {part["@id"] for part in root["hasPart"]}
        assert {"inputs/data.csv", "outputs/stdout.log"} <= parts
        assert "outputs/deep%20dir/50%25%20done" in parts
        assert "Contains every regular file" in root["description"]
        assert "novafabric:leftOut" not in root

    def test_a_special_file_is_said_to_be_left_out(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs on this platform")
        os.mkfifo(minimal_capsule_dir / "pipe")
        out = tmp_path / "out.zip"

        result = CliRunner().invoke(
            app, ["export-rocrate", str(minimal_capsule_dir), "--output", str(out)]
        )

        assert result.exit_code == 0, result.output
        assert "pipe: left out, not a regular file" in result.output
        with zipfile.ZipFile(out) as zf:
            root = self._root(zf)
        assert "pipe: left out, not a regular file" in root["novafabric:leftOut"]
        assert "Does not contain every file" in root["description"]

    def test_a_name_that_climbs_out_on_windows_is_left_out(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        if os.sep != "/":
            pytest.skip("a backslash is a separator here")
        (minimal_capsule_dir / "..\\up").write_text("x")
        out = tmp_path / "out.zip"

        export_ro_crate(minimal_capsule_dir, out)

        with zipfile.ZipFile(out) as zf:
            assert "..\\up" not in zf.namelist()
            assert any("..\\up" in line for line in self._root(zf)["novafabric:leftOut"])

    def test_the_byte_limit_leaves_no_archive(
        self, minimal_capsule_dir: Path, tmp_path: Path
    ) -> None:
        out = tmp_path / "out.zip"

        with pytest.raises(RoCrateTooLargeError):
            export_ro_crate(minimal_capsule_dir, out, max_bytes=10)

        assert not out.exists()

    def test_an_archive_inside_the_capsule_never_packs_itself(
        self, minimal_capsule_dir: Path
    ) -> None:
        out = minimal_capsule_dir / "crate.zip"

        export_ro_crate(minimal_capsule_dir, out)
        export_ro_crate(minimal_capsule_dir, out)

        with zipfile.ZipFile(out) as zf:
            assert "crate.zip" not in zf.namelist()
