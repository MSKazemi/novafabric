"""``{"password": "…"}`` is masked (pack 0.15.4, rule ``password-field``).

Tool arguments, tool results and messages hold secrets under a quoted key, in a record
and in JSON text inside a string. Every value here is synthetic.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_record_line,
    redact_secrets_in_text,
    rules_newer_than,
    scan_text_rule_ids,
)

#: Built from pieces: no scanner takes it for a real credential.
_VALUE = "Zq9x" + "Placehold3r"
_SIGNS = "Zq9x$" + "Pl&ce;h(3r)!"
_MARKER = "[REDACTED:password-field]"


def _records(key: str, value: str) -> list[dict[str, Any]]:
    args = {key: value}
    return [
        {"tool": "db", "arguments": args},
        {"tool": "db", "arguments": json.dumps(args)},
        {"tool": "db", "arguments": {"servers": [args]}},
        {"messages": [{"role": "user", "content": "use " + json.dumps(args) + " now"}]},
        {"messages": [{"role": "assistant", "tool_calls": [
            {"function": {"name": "f", "arguments": json.dumps(args, indent=2)}}]}]},
        {"content": json.dumps({"body": json.dumps(args)})},
    ]


@pytest.mark.parametrize("key", ["password", "db_password", "Passwd", "PASSPHRASE", "userPassword"])
@pytest.mark.parametrize("value", [_VALUE, _SIGNS], ids=["plain", "signs"])
def test_no_part_of_the_value_stays(key: str, value: str) -> None:
    for record in _records(key, value):
        line = json.dumps(record)
        for out in (redact_secrets_in_text(line), redact_record_line(line)):
            assert "Zq9x" not in out, out
            assert redact_secrets_in_text(out) == out
            json.loads(out)
        shown = redact_json_strings(record)
        assert "Zq9x" not in json.dumps(shown), shown
        assert shown == json.loads(redact_secrets_in_text(line))


def test_a_python_dictionary_is_read_too() -> None:
    assert _VALUE not in redact_secrets_in_text(repr({"password": _VALUE, "n": 1}))


def test_a_value_another_rule_knows_keeps_its_name_and_keeps_no_rest() -> None:
    github = "ghp_" + "NOTAREAL0token1value2for3tests4only5"
    whole = redact_secrets_in_text(json.dumps({"password": github}))
    assert whole == '{"password": "[REDACTED:github-token]"}'
    assert redact_json_strings({"password": github}) == json.loads(whole)
    record = {"password": "0123456789abcdef" * 4 + "-" + _VALUE}
    out = redact_secrets_in_text(json.dumps(record))
    assert _VALUE not in out, out
    assert redact_json_strings(record) == json.loads(out)


def test_nova_redact_masks_every_file_and_the_manifest(tmp_path: Path) -> None:
    record = {"tool": "db", "arguments": {"password": _VALUE}}
    (tmp_path / "trace.jsonl").write_text(json.dumps(record) + "\n")
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "o.json").write_text(json.dumps(record, indent=2))
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id="01HX0000000000000000000000")
    proof = scanner.scan_and_redact()
    assert _VALUE not in (tmp_path / "trace.jsonl").read_text()
    assert _VALUE not in (tmp_path / "outputs" / "o.json").read_text()
    assert {f["rule_id"] for f in proof["findings"]} == {"password-field"}
    redacted, _, _ = scanner.redact_manifest({"params": {"password": _VALUE}})
    assert redacted == {"params": {"password": _MARKER}}


@pytest.mark.parametrize("record", [
    {"password": "required"},
    {"password": "changeme"},
    {"password": "12345678"},
    {"password": "Pa55"},
    {"password": "must be 8 characters or more"},
    {"password": "vault:kv/data/db1"},
    {"password": "env:DB_PASSWORD_2"},
    {"password": "your-password-1"},
    {"password": "/run/secrets/db1"},
    {"password": "secrets.get(db1)"},
    {"password": {"type": "string", "minLength": 8}},
    {"a-starred-password": "?n=https%3A%2F%2Fu%3A%2A%2A%2A%40h"},
    {"password_hash_algorithm": _VALUE},
    {"password_field": _VALUE},
    {"token": _VALUE},
    {"secret": _VALUE},
    {"api_key": _VALUE},
    {"note": "password", "value": _VALUE},
])
def test_a_field_that_holds_no_password_is_left(record: dict[str, Any]) -> None:
    line = json.dumps(record)
    assert redact_secrets_in_text(line) == line
    assert redact_json_strings(record) == record


def test_an_older_capsule_is_compared_without_the_rule() -> None:
    record = {"password": _VALUE}
    assert "password-field" in rules_newer_than("0.15.3")
    assert redact_json_strings(record, pack="0.15.3") == record
    assert scan_text_rule_ids(json.dumps(record)) == ["password-field"]


@pytest.mark.parametrize("unit", [
    'password":"', 'password": "Aa1', '{"password":"Aa1bcdefgh" ', 'password\\": \\"Aa1bcdefgh',
    'password":"[REDACTED:x]', 'password":"Aa1bcdefgh"\n ',
])
def test_the_time_for_a_long_line_is_bounded(unit: str) -> None:
    def seconds(text: str) -> float:
        began = time.process_time()
        redact_secrets_in_text(text)
        return time.process_time() - began

    line = unit * (200_000 // len(unit))
    small = min(seconds(line[: len(line) // 8]) for _ in range(3))
    assert seconds(line) < 24 * small + 1
