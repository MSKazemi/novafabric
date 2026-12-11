"""nova a2a-objects — CLI surface for ADR-0149 D1 / NF-172."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

DOC = {
    "tasks": [{"id": "task-1", "state": "completed", "sessionId": "s-9"}],
    "messages": [{"messageId": "msg-1", "role": "agent",
                  "parts": [{"kind": "text", "text": "secret"}]}],
    "artifacts": [{"name": "r.pdf", "content_hash": "sha256:" + "c" * 64}],
}


@pytest.fixture()
def objects_file(tmp_path: Path) -> Path:
    p = tmp_path / "objects.json"
    p.write_text(json.dumps(DOC))
    return p


def _map(objects: Path, out: Path):
    return runner.invoke(app, ["a2a-objects", "map", "--objects", str(objects),
                               "--out", str(out)])


def test_map_writes_a_facet_with_a_manifest_and_digest(
    objects_file: Path, tmp_path: Path
) -> None:
    out = tmp_path / "facet.json"
    result = _map(objects_file, out)

    assert result.exit_code == 0, result.output
    facet = json.loads(out.read_text())
    assert facet["roundtrip_digest"].startswith("sha256:")
    assert facet["mapping_manifest"]
    assert facet["tasks"][0]["task_id"] == "task-1"


def test_message_content_never_reaches_the_facet(
    objects_file: Path, tmp_path: Path
) -> None:
    out = tmp_path / "facet.json"
    _map(objects_file, out)
    assert "secret" not in out.read_text()


def test_map_reports_fields_it_does_not_carry(
    objects_file: Path, tmp_path: Path
) -> None:
    result = _map(objects_file, tmp_path / "facet.json")
    assert "not carried" in result.output or "unmapped" in result.output


def test_roundtrip_passes_on_an_untouched_facet(
    objects_file: Path, tmp_path: Path
) -> None:
    facet = tmp_path / "facet.json"
    assert _map(objects_file, facet).exit_code == 0

    result = runner.invoke(app, ["a2a-objects", "roundtrip", "--facet", str(facet)])
    assert result.exit_code == 0, result.output


def test_roundtrip_exits_one_and_names_the_object_when_tampered(
    objects_file: Path, tmp_path: Path
) -> None:
    facet_path = tmp_path / "facet.json"
    assert _map(objects_file, facet_path).exit_code == 0

    doc = json.loads(facet_path.read_text())
    doc["tasks"][0]["lifecycle_state"] = "failed"
    facet_path.write_text(json.dumps(doc))

    result = runner.invoke(app, ["a2a-objects", "roundtrip",
                                 "--facet", str(facet_path)])
    assert result.exit_code == 1, result.output
    assert "task" in result.output


def test_an_empty_document_writes_nothing_and_exits_zero(tmp_path: Path) -> None:
    p = tmp_path / "empty.json"
    p.write_text("{}")
    result = runner.invoke(app, ["a2a-objects", "map", "--objects", str(p)])
    assert result.exit_code == 0


def test_a_malformed_object_exits_two(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text(json.dumps({"tasks": [{"state": "done"}]}))
    result = runner.invoke(app, ["a2a-objects", "map", "--objects", str(p)])
    assert result.exit_code == 2


def test_a_missing_file_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(app, ["a2a-objects", "map", "--objects",
                                 str(tmp_path / "nope.json")])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    "document", [{"run_id": "r"}, {"run_id": "r", "facets": {"other": {}}}, {}]
)
def test_roundtrip_of_a_document_without_a_facet_is_bad_input(
    tmp_path: Path, document: dict[str, object]
) -> None:
    """Nothing to check is not the same result as a digest that diverged."""
    doc = tmp_path / "capsule.json"
    doc.write_text(json.dumps(document))
    result = runner.invoke(app, ["a2a-objects", "roundtrip", "--facet", str(doc)])
    assert result.exit_code == 2, result.output
    assert "no a2a_objects facet" in result.output.lower()
    assert "recorded_digest" not in result.output


@pytest.mark.parametrize(
    "content",
    [
        b'{"tasks": "\xff"}',
        b'{"tasks": ' + b"1" * 5000 + b"}",
        b"[" * 200_000 + b"]" * 200_000,
    ],
    ids=["not-utf8", "huge-int", "deep-nesting"],
)
@pytest.mark.parametrize("command", [("map", "--objects"), ("roundtrip", "--facet")])
def test_an_unreadable_input_file_exits_two(
    tmp_path: Path, command: tuple[str, str], content: bytes
) -> None:
    doc = tmp_path / "input.json"
    doc.write_bytes(content)
    result = runner.invoke(app, ["a2a-objects", command[0], command[1], str(doc)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "could not read" in result.output.lower()


def test_roundtrip_prints_markup_like_input_literally(tmp_path: Path) -> None:
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps({"roundtrip_digest": "x", "tasks": "[/x]"}))
    result = runner.invoke(app, ["a2a-objects", "roundtrip", "--facet", str(invalid)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "[/x]" in result.output

    diverged = tmp_path / "diverged.json"
    diverged.write_text(
        json.dumps(
            {
                "roundtrip_digest": "x",
                "tasks": [{"kind": "[/k]", "task_id": "[/x]", "lifecycle_state": "s"}],
            }
        )
    )
    result = runner.invoke(app, ["a2a-objects", "roundtrip", "--facet", str(diverged)])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "diverged: [/k] '[/x]'" in result.output


def test_map_refuses_an_unknown_top_level_key(tmp_path: Path) -> None:
    """A misspelled section must not be skipped while the rest is mapped."""
    doc = tmp_path / "objects.json"
    doc.write_text(json.dumps({"tasks": DOC["tasks"], "mesages": DOC["messages"]}))
    out = tmp_path / "facet.json"
    result = _map(doc, out)
    assert result.exit_code == 2, result.output
    assert "mesages" in result.output
    assert not out.exists()
