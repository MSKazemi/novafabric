"""No write path overwrites a file a capsule's seal covers, one test per class.

Output options are covered by ``test_output_never_overwrites_a_sealed_file``.
Here: database files, directories a command names its files in, a directory given
as an output, paths named in a server request, and the library writers that add
to a finished capsule.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.serve.app import create_app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()
#: Empty in a capture that calls no model, and so a valid empty database.
COVERED = "model-calls.jsonl"


def _capture(tmp_path: Path, code: str = "print('hi')") -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    capsule = orch.run(command=[sys.executable, "-c", code]).capsule_dir
    assert (capsule / ".seal").is_dir()
    return capsule


def _verify(capsule: Path) -> int:
    return runner.invoke(app, ["verify", str(capsule)]).exit_code


def _state(capsule: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(capsule).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(capsule.rglob("*"))
    }


def _assert_refused(capsule: Path, args: list[str]) -> None:
    before = _state(capsule)

    result = runner.invoke(app, args, terminal_width=400)

    said = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "Nothing was written" in said, result.output
    assert _state(capsule) == before
    assert _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize(
    "args",
    [
        ["kg", "init", "--path", "{file}"],
        ["kg", "status", "--path", "{file}"],
        ["kg", "alias", "list", "x", "--alias-db", "{file}"],
        ["kg", "entity-queue", "list", "--queue-db", "{file}"],
        ["ingest-capsule", "--db-path", "{file}"],
        ["search", "x", "--db-path", "{file}"],
        ["policy", "list", "--db", "{file}"],
        ["rollback", "a@1", "--to", "staging", "--db", "{file}"],
    ],
    ids=lambda args: " ".join(args[:-2]),
)
def test_a_database_option_never_names_a_sealed_file(args: list[str], tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    assert (capsule / COVERED).stat().st_size == 0

    _assert_refused(capsule, [a.format(file=capsule / COVERED) for a in args])


DIRECTORY_COMMANDS: dict[str, list[str]] = {
    "export-annex-iv": [
        "export-annex-iv", "{source}", "--deployment-id", "d1", "--output-dir", "{dir}"],
    "export-blob": ["export-blob", "-c", "{source}", "--dest", "{dir}"],
    "session new": ["session", "new", "--kind", "conversation", "--session-dir", "{dir}"],
    "seal init": ["seal", "init", "--home", "{dir}"],
    "replay": ["replay", "{source}", "--output-dir", "{dir}"],
}


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("where", ["", "outputs", "new/below"], ids=["root", "below", "new"])
@pytest.mark.parametrize("name", DIRECTORY_COMMANDS)
def test_a_directory_option_never_points_into_a_sealed_capsule(
    name: str, where: str, tmp_path: Path
) -> None:
    capsule = _capture(tmp_path)
    source = _capture(tmp_path)
    target = capsule / where if where else capsule

    _assert_refused(
        capsule,
        [a.format(source=source, dir=target) for a in DIRECTORY_COMMANDS[name]],
    )


@pytest.mark.usefixtures("sealing")
def test_a_directory_option_outside_every_capsule_works(tmp_path: Path) -> None:
    source = _capture(tmp_path)

    result = runner.invoke(
        app, ["export-blob", "-c", str(source), "--dest", str(tmp_path / "blobs")]
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "blobs").is_dir() and _verify(source) == 0


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("where", ["", "outputs"], ids=["root", "below"])
def test_an_output_option_never_names_a_directory_in_a_sealed_capsule(
    where: str, tmp_path: Path
) -> None:
    capsule = _capture(tmp_path)
    (capsule / "outputs").mkdir(exist_ok=True)
    source = _capture(tmp_path)

    _assert_refused(
        capsule,
        ["export-examiner", "bagit", source.name, "-d", str(source.parent),
         "-o", str(capsule / where)],
    )


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("target", [COVERED, "outputs"])
def test_a_server_request_never_writes_over_a_sealed_capsule(
    target: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capture(tmp_path)
    (capsule / "outputs").mkdir(exist_ok=True)
    monkeypatch.setenv("NOVAFABRIC_SERVE_PATH_ROOTS", str(tmp_path))
    server = create_app(
        token="t", capsule_dir=capsule.parent, db_path=tmp_path / "r.db", static_dir=None
    )
    client = TestClient(server, base_url="http://127.0.0.1", raise_server_exceptions=False)
    before = _state(capsule)

    response = client.post(
        "/api/admin/rebuild-metadata-db",
        headers={"Authorization": "Bearer t"},
        json={"confirmed": True, "target_db": str(capsule / target)},
    )

    assert response.status_code == 409, response.text
    assert "Nothing was written" in response.json()["detail"]
    assert _state(capsule) == before and _verify(capsule) == 0


def _comment(capsule: Path) -> None:
    from novafabric.capsule.comments import Comment, append_comment

    append_comment(
        capsule / "comments.jsonl",
        Comment(subject="sha256:" + "0" * 64, subject_kind="capsule", author="a", body="b"),
    )


def _facet(capsule: Path) -> None:
    from novafabric.eval.dataset_provenance import DatasetProvenanceFacet, write_facet

    write_facet(capsule, DatasetProvenanceFacet(name="d", source="s", version="1"))


def _lineage(capsule: Path) -> None:
    from novafabric.lineage._writer import LineageWriter

    LineageWriter(capsule_dir=capsule, run_id=capsule.name).write([])


def _consumption(capsule: Path) -> None:
    from novafabric.registry.service import record_asset_consumption

    record_asset_consumption("a@1", "production", capsule)


#: writer -> (the file it writes, the call).
LIBRARY_WRITERS: dict[str, tuple[str, Callable[[Path], None]]] = {
    "append_comment": ("comments.jsonl", _comment),
    "write_facet": ("extensions/dev.novafabric.dataset-provenance/d.json", _facet),
    "LineageWriter.write": ("lineage.jsonl", _lineage),
    "record_asset_consumption": ("assets.jsonl", _consumption),
}


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", LIBRARY_WRITERS)
def test_a_library_writer_never_rewrites_a_sealed_file(name: str, tmp_path: Path) -> None:
    written, call = LIBRARY_WRITERS[name]
    code = (
        "import os, pathlib; p = pathlib.Path(os.environ['NOVAFABRIC_CAPSULE_DIR']) / "
        f"'{written}'; p.parent.mkdir(parents=True, exist_ok=True); p.touch()"
    )
    capsule = _capture(tmp_path, code)
    assert (capsule / written).is_file() and _verify(capsule) == 0
    before = _state(capsule)

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        call(capsule)

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_comment_add_refuses_a_sealed_comment_log(tmp_path: Path) -> None:
    code = (
        "import os; open(os.path.join(os.environ['NOVAFABRIC_CAPSULE_DIR'], "
        "'comments.jsonl'), 'w').close()"
    )
    capsule = _capture(tmp_path, code)

    _assert_refused(
        capsule,
        ["comment", "add", "--subject", str(capsule), "--author", "a", "--body", "b"],
    )
