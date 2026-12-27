"""Guard: the dashboard's table of upload checks agrees with the server's registry.

The command form offers Run with a file chooser for the commands in
``ui/dashboard/src/components/dashboard/commands/consoleUploadOperations.json``. Each entry
names the server's operation (its slug), the form field of each parameter, which parameters
hold a file (sent as base64) or a public key (sent as text), and the size caps the form
refuses a file at. The server's side is ``UPLOAD_OPERATIONS``. The two are written by hand
in two languages, so this test derives every one of those facts from the server's models.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from novafabric.serve.console_upload import UPLOAD_OPERATIONS, UploadOperation

REPO_ROOT = Path(__file__).resolve().parents[2]
TABLE_JSON = (
    REPO_ROOT / "ui/dashboard/src/components/dashboard/commands/consoleUploadOperations.json"
)

#: Commands that print that JSON with no switch.
PRINTS_JSON = {
    "nova a2a-card verify",
    "nova assure-alarm check",
    "nova assure-impact report",
    "nova assure-run check",
    "nova replay-equivalence check",
    "nova assure-baseline verify",
}

#: A file the command takes as a path and the server takes as its text.
TEXT_FILES = {"public_key"}


def _table() -> dict[str, dict[str, Any]]:
    data = json.loads(TABLE_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _by_command() -> dict[str, UploadOperation]:
    return {op.command: op for op in UPLOAD_OPERATIONS.values()}


def _schema_of(op: UploadOperation, name: str) -> dict[str, Any]:
    """The schema of the parameter *name*, without its ``null`` alternative."""
    schema: dict[str, Any] = op.params.model_json_schema()["properties"][name]
    for option in schema.get("anyOf", []):
        if option.get("type") != "null":
            return {**schema, **option}
    return schema


def test_every_upload_operation_has_an_entry_and_no_other() -> None:
    assert sorted(_table()) == sorted(_by_command())


def test_each_entry_names_the_slug_and_every_parameter_once() -> None:
    for command, op in _by_command().items():
        entry = _table()[command]
        assert entry["slug"] == op.slug, command
        named = [name for part in ("files", "texts", "params") for name in entry.get(part, {})]
        assert sorted(named) == sorted(op.params.model_fields), command


def test_the_files_and_the_text_files_are_those_of_the_server() -> None:
    for command, op in _by_command().items():
        entry = _table()[command]
        assert sorted(entry["files"]) == sorted(op.files), command
        expected = sorted(TEXT_FILES & set(op.params.model_fields))
        assert sorted(entry.get("texts", {})) == expected, command


def test_the_size_caps_are_those_of_the_server() -> None:
    for command, op in _by_command().items():
        entry = _table()[command]
        texts = {name: _schema_of(op, name)["maxLength"] for name in entry.get("texts", {})}
        assert entry["maxBytes"] == {**op.files, **texts}, command
        assert entry.get("totalBytes") == op.total_cap, command


def test_the_parameters_a_run_needs_are_those_the_server_requires() -> None:
    for command, op in _by_command().items():
        entry = _table()[command]
        required = {name for name, f in op.params.model_fields.items() if f.is_required()}
        assert sorted(entry.get("required", [])) == sorted(required - set(op.files)), command


def test_the_list_parameters_are_the_arrays_of_the_server() -> None:
    for command, op in _by_command().items():
        entry = _table()[command]
        arrays = {
            name for name in op.params.model_fields if _schema_of(op, name).get("type") == "array"
        }
        assert sorted(entry.get("lists", [])) == sorted(arrays), command


def test_each_entry_names_the_switch_that_makes_the_terminal_print_the_same() -> None:
    for command, entry in _table().items():
        expected = {} if command in PRINTS_JSON else {"json": "true"}
        assert entry["sameAsCli"] == expected, command
