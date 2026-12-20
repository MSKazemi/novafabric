"""Proxies, config and log files, store directories and two library writers.

None of them takes its target from an ``--output`` option, so each is checked here.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.capture.capsule import CapsuleWriter
from novafabric.cli.main import app
from novafabric.compliance.export.aibom import AIBOMExporter
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.storage._migration import run_migration

from .test_no_write_path_overwrites_a_sealed_file import (
    COVERED,
    _assert_refused,
    _capture,
    _state,
    _verify,
)
from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

PROXIES: dict[str, list[str]] = {
    "mcp stdio": ["mcp-proxy", "--capsule-dir", "{capsule}", "--", sys.executable, "-c", "pass"],
    "mcp http": [
        "mcp-proxy", "--capsule-dir", "{capsule}", "--listen", "127.0.0.1:8790",
        "--upstream-url", "http://127.0.0.1:9"],
    "api": ["api-proxy", "--capsule-dir", "{capsule}", "--upstream-url", "http://127.0.0.1:9"],
}


@pytest.fixture
def no_listening(monkeypatch: pytest.MonkeyPatch) -> None:
    """A proxy that is let through returns at once instead of serving."""
    from novafabric.proxy.mcp_proxy import MCPHttpProxy

    monkeypatch.setattr(ApiProxy, "run", lambda self: 0)
    monkeypatch.setattr(MCPHttpProxy, "run", lambda self: 0)


@pytest.mark.usefixtures("sealing", "no_listening")
@pytest.mark.parametrize("name", PROXIES)
def test_a_proxy_does_not_record_into_a_sealed_capsule(name: str, tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    _assert_refused(capsule, [a.replace("{capsule}", str(capsule)) for a in PROXIES[name]])


@pytest.mark.usefixtures("sealing", "no_listening")
def test_a_proxy_does_not_take_a_sealed_capsule_as_the_active_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule))
    monkeypatch.setenv("NOVAFABRIC_SPAN_ID", "0" * 16)

    _assert_refused(capsule, ["api-proxy", "--upstream-url", "http://127.0.0.1:9"])


@pytest.mark.usefixtures("sealing")
def test_the_capsule_writer_does_not_reopen_a_sealed_capsule(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _state(capsule)

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        CapsuleWriter(run_id=capsule.name, base_dir=capsule.parent).open()

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_the_group_mapping_does_not_rewrite_a_sealed_file(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    _assert_refused(
        capsule,
        ["server", "scim-map-group", "g", "writer", "--config", str(capsule / "capsule.yaml")],
    )


def _empty_database(path: Path) -> Path:
    sqlite3.connect(path).close()
    return path


@pytest.mark.usefixtures("sealing")
def test_the_migration_log_is_not_appended_to_a_sealed_file(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    source = _empty_database(tmp_path / "registry.db")

    _assert_refused(
        capsule,
        ["migrate-to-postgres", "--source", str(source), "--target", "postgresql://u@localhost/d",
         "--dry-run", "--log", str(capsule / COVERED)],
    )


@pytest.mark.usefixtures("sealing")
def test_the_migration_function_does_not_log_to_a_sealed_file(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    source = _empty_database(tmp_path / "registry.db")
    before = _state(capsule)

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        run_migration(source, "unused", dry_run=True, log_path=capsule / COVERED)

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_the_aibom_exporter_does_not_write_over_a_sealed_file(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _state(capsule)
    document: Any = None  # the path is checked before the document is read

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        AIBOMExporter().export_json(document, capsule / "capsule.yaml")

    assert _state(capsule) == before and _verify(capsule) == 0


DIRECTORIES: dict[str, list[str]] = {
    "collector rebuild": ["collector", "rebuild", "--target", "{dir}"],
    "diagnose": ["diagnose", "no-such-run", "--intervene", "--replay-dir", "{dir}"],
    "import": ["import", "{source}", "--capsule-dir", "{dir}"],
}


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", DIRECTORIES)
def test_a_command_does_not_add_its_files_to_a_sealed_capsule(
    name: str, tmp_path: Path
) -> None:
    capsule = _capture(tmp_path)
    source = tmp_path / "batch"
    source.mkdir()

    _assert_refused(
        capsule,
        [a.format(dir=capsule / "added", source=source) for a in DIRECTORIES[name]],
    )


def _assert_export_refused(args: list[str]) -> None:
    result = CliRunner().invoke(app, args)

    assert result.exit_code == 2, f"{result.output}{result.exception!r}"
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Export refused:" in result.output
    assert "Nothing was written" in result.output


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("worm", [[], ["--worm"]], ids=["plain", "worm"])
@pytest.mark.parametrize(
    "uri", ["file://{dir}", "FILE://{dir}", "file:{dir}", "file://localhost{dir}"]
)
def test_a_blob_export_to_a_file_uri_writes_nothing_into_a_sealed_capsule(
    uri: str, worm: list[str], tmp_path: Path
) -> None:
    """The option check reads no URI, so the command refuses the destination."""
    source = _capture(tmp_path)
    capsule = _capture(tmp_path)
    before = _state(capsule)
    dest = uri.format(dir=capsule / "exports")

    _assert_export_refused(["export-blob", "-c", str(source), "--dest", dest, *worm])

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_refused_worm_export_does_not_lock_blobs_already_in_the_capsule(
    tmp_path: Path,
) -> None:
    source = _capture(tmp_path)
    capsule = _capture(tmp_path)
    outside = tmp_path / "out"
    first = CliRunner().invoke(app, ["export-blob", "-c", str(source), "--dest", str(outside)])
    assert first.exit_code == 0, first.output
    shutil.copytree(outside, capsule / "exports")
    blobs = sorted((capsule / "exports" / "objects").iterdir())
    modes = [blob.stat().st_mode for blob in blobs]
    before = _state(capsule)

    dest = (capsule / "exports").as_uri()
    _assert_export_refused(["export-blob", "-c", str(source), "--dest", dest, "--worm"])

    assert blobs and [blob.stat().st_mode for blob in blobs] == modes
    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_blob_export_refuses_a_link_from_the_destination_into_a_sealed_capsule(
    tmp_path: Path,
) -> None:
    """The destination itself is outside; its blob directory is not."""
    source = _capture(tmp_path)
    capsule = _capture(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "objects").symlink_to(capsule, target_is_directory=True)
    before = _state(capsule)

    _assert_export_refused(["export-blob", "-c", str(source), "--dest", out.as_uri()])

    assert _state(capsule) == before and _verify(capsule) == 0
