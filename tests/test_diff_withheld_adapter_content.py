"""``nova diff`` names adapter content a content policy withheld; it never reads as unchanged."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture._content_projection import (
    NOT_RECORDED_TEXT,
    WITHHELD_TEXT,
    apply_stream_content_policy,
)
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.cli.main import app
from novafabric.diff import DiffEngine

STREAM = "a2a-tasks.jsonl"


def _capsule(
    directory: Path, text: str, keys: Path | None, *, key: bool = True, error: str | None = None
) -> Path:
    """A capsule whose task stream holds *text*, projected when *keys* is given."""
    directory.mkdir()
    entry: dict[str, Any] = {"direction": "request", "input": text}
    if keys is not None:
        if key:
            load_or_create_digest_key(keys)
        policy = resolve_run_content_policy(preview=True, level="standard", key_dir=keys)
        entry, _ = apply_stream_content_policy(entry, ("input",), policy)
    (directory / STREAM).write_text(json.dumps(entry) + "\n")
    manifest: dict[str, Any] = {"run_id": "r", "status": "success"}
    if error is not None:
        manifest = {"run_id": "r", "status": "failure", "error": {"type": "E", "message": error}}
    (directory / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return directory


def _gate(a: Path, b: Path) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])
    return result.exit_code, result.output


def test_the_same_content_under_one_key_agrees(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a", "x", tmp_path / "k")
    b = _capsule(tmp_path / "b", "x", tmp_path / "k")
    report = DiffEngine().compare(a, b)
    assert report.is_complete and "withheld_not_compared" not in report.as_dict()
    assert _gate(a, b)[0] == 0


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        ({"text": "y", "keys": "k"}, "digests differ"),
        ({"text": "x", "keys": "k2"}, "digest from another installation"),
        ({"text": "x", "keys": "k3", "key": False}, "digest unavailable"),
        ({"text": "x", "keys": None}, "content digests on one side only"),
    ],
)
def test_withheld_content_that_may_differ_is_named_and_fails_the_gate(
    tmp_path: Path, other: dict[str, Any], reason: str
) -> None:
    a = _capsule(tmp_path / "a", "x", tmp_path / "k")
    keys = other["keys"] and tmp_path / other["keys"]
    b = _capsule(tmp_path / "b", other["text"], keys, key=other.get("key", True))
    report = DiffEngine().compare(a, b)
    assert report.as_dict()["withheld_not_compared"] == {STREAM: reason}
    assert report.as_dict()["complete"] is False
    code, output = _gate(a, b)
    assert code == 2, output
    assert "withheld" in output and "No differences found.\n" not in output


def test_an_unreadable_line_leaves_withheld_content_uncompared(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a", "x", tmp_path / "k")
    b = _capsule(tmp_path / "b", "x", tmp_path / "k")
    with (b / STREAM).open("a") as stream:
        stream.write("{not json\n")
    assert DiffEngine().compare(a, b).withheld_not_compared == {STREAM: "digest unavailable"}


def test_two_failures_with_a_withheld_message_are_not_shown_to_agree(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a", "x", tmp_path / "k", error=WITHHELD_TEXT)
    b = _capsule(tmp_path / "b", "x", tmp_path / "k", error=WITHHELD_TEXT)
    code, output = _gate(a, b)
    assert code == 2 and "the run's error message" in output


def test_stored_content_is_reported_as_before(tmp_path: Path) -> None:
    a = _capsule(tmp_path / "a", "x", None, error="one")
    b = _capsule(tmp_path / "b", "y", None, error="two")
    report = DiffEngine().compare(a, b)
    assert report.is_complete and not report.has_changes
    assert "withheld_not_compared" not in report.as_dict()


def test_a_field_past_the_listed_names_is_compared_too(tmp_path: Path) -> None:
    load_or_create_digest_key(tmp_path / "k")
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=tmp_path / "k")

    def capsule(name: str, last: str) -> Path:
        directory = _capsule(tmp_path / name, "x", None)
        fields = {f"f{i}": {"text": "x"} for i in range(70)}
        entry, _ = apply_stream_content_policy({**fields, "f69": {"text": last}}, (), policy)
        (directory / STREAM).write_text(json.dumps(entry) + "\n")
        return directory

    a, same, other = capsule("a", "x"), capsule("b", "x"), capsule("c", "y")
    assert DiffEngine().compare(a, same).withheld_not_compared == {}
    assert DiffEngine().compare(a, other).withheld_not_compared == {STREAM: "digests differ"}


def _plain(directory: Path, *entries: dict[str, Any], error: str | None = None) -> Path:
    """A capsule as the default level writes it: a digest instead of the content."""
    _capsule(directory, "x", None, error=error)
    (directory / STREAM).write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    return directory


@pytest.mark.parametrize(
    ("a", "b", "reason"),
    [
        ({"input_digest": "sha256:1"}, {"input_digest": "sha256:1"}, None),
        ({"input_digest": "sha256:1"}, {"input_digest": "sha256:2"}, "digests differ"),
        ({"digest": "hmac-sha256:1", "digest_key_id": "k"},
         {"digest": "hmac-sha256:2", "digest_key_id": "k"}, "digests differ"),
        ({"digest": "hmac-sha256:1", "digest_key_id": "k"},
         {"digest": "hmac-sha256:1", "digest_key_id": "other"},
         "digest from another installation"),
        ({"digest": "sha256:1"}, {"digest": "hmac-sha256:1", "digest_key_id": "k"},
         "digest unavailable"),
        ({"digest_omitted": "no key"}, {"digest_omitted": "no key"}, "digest unavailable"),
        ({"state": "done"}, {"state": "done"}, "digest unavailable"),  # over the size cap
        ({"input_digest": "sha256:1"}, {"input": "x"}, "content digests on one side only"),
    ],
)
def test_content_the_default_level_leaves_out_is_noted_and_passes_the_gate(
    tmp_path: Path, a: dict[str, Any], b: dict[str, Any], reason: str | None
) -> None:
    left, right = _plain(tmp_path / "a", a), _plain(tmp_path / "b", b)
    document = DiffEngine().compare(left, right).as_dict()
    assert document.get("not_recorded") == (None if reason is None else {STREAM: reason})
    assert document["complete"] is True and "withheld_not_compared" not in document
    code, output = _gate(left, right)
    assert code == 0 and "No differences found.\n" in output
    assert (STREAM in output) is (reason is not None)


def test_two_failures_without_a_recorded_message_are_noted_and_pass_the_gate(
    tmp_path: Path,
) -> None:
    a = _plain(tmp_path / "a", {"input": "x"}, error=NOT_RECORDED_TEXT)
    b = _plain(tmp_path / "b", {"input": "x"}, error=NOT_RECORDED_TEXT)
    code, output = _gate(a, b)
    assert code == 0, output
    assert "the run's error message: not recorded at this capture level" in output
    withheld = _plain(tmp_path / "c", {"input": "x"}, error=WITHHELD_TEXT)
    assert _gate(a, withheld)[0] == 2

