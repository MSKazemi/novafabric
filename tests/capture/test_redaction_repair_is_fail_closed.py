"""Repairing a redacted YAML or JSON file never shows more than the text redaction did.

The repair only adds quotes (``''`` where ``drop`` left nothing) to the redacted text. Where
that does not give the file its types back, the redacted text stands as it is.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture import _structured_redaction as repair
from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_secrets_in_text,
    redact_structured_text,
)

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"

# Assembled at runtime: no contiguous provider-shaped token in the source bytes.
GITHUB_TOKEN = "ghp" + "_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
AWS_SECRET = ("Ab3dEf6hIj/+" * 4)[:40]
AWS_DIGITS = "7351902846" * 4
HEX_64 = "9f3a7c1e" * 8
NUMBER_SECRET = "7351902846" * 6 + "4821"
PEM_BODY = [
    "MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn/ygWyF8PbnGy0AHB7MhgHcTz6sE2I2yPB",
    "aFDrBz9vFqU5yK5u5ElOrHXbVZ4QcCjJ1jRZ8m0nW9kYqGmFq3dX0oXqkK7yVwT",
    "kqgqS8s1rN2bJ6mKf0dLwPzJ5xY2nC4hQvTtR9aE7uBiGoSxMlDcHjVeWyUkAzNp",
]
PEM = [
    "-----BEGIN RSA " + "PRIVATE KEY-----",
    *PEM_BODY,
    "-----END RSA " + "PRIVATE KEY-----",
]

SECRETS = (GITHUB_TOKEN, AWS_SECRET, AWS_DIGITS, HEX_64, NUMBER_SECRET, *PEM_BODY)

#: name, text. Every shape a value can take beside a secret.
SHAPES: list[tuple[str, str]] = [
    ("a.yaml", f"note: {GITHUB_TOKEN}\n"),
    ("a.yaml", f"note: {GITHUB_TOKEN}/dir\nkept: 1\n"),
    ("a.yaml", f"- {GITHUB_TOKEN}\n- kept\n"),
    ("a.yaml", f"command: [tool, {GITHUB_TOKEN}]\n"),
    ("a.yaml", f"{GITHUB_TOKEN}: value\n"),
    ("a.yaml", f"note: |\n  {GITHUB_TOKEN}\nother: {GITHUB_TOKEN}\n"),
    ("a.yaml", f"note: 'first\n  {GITHUB_TOKEN} last'\nother: {GITHUB_TOKEN}\n"),
    ("a.yaml", f'note: "{GITHUB_TOKEN}"\n'),
    ("a.yaml", f"note: {GITHUB_TOKEN} # why\n"),
    ("a.yaml", f"note: first\n  {GITHUB_TOKEN}\n"),
    ("a.yaml", "key:\n" + "".join(f"- {line}\n" for line in PEM)),
    ("a.yaml", "key: |\n" + "".join(f"  {line}\n" for line in PEM)),
    ("a.yaml", f"aws_secret_access_key:\n  - {AWS_SECRET}\n"),
    ("a.yaml", f"aws_secret_access_key:\n{AWS_DIGITS}\n"),
    ("a.yaml", f"api_key: 0x{HEX_64}\n"),
    ("a.yaml", f"job: {NUMBER_SECRET}\n"),
    ("env.lock", f"locale:\n  lang: {GITHUB_TOKEN}\n"),
    ("a.json", '{"id": %s, "kept": 7}\n' % NUMBER_SECRET),
    ("a.json", "[%s]" % NUMBER_SECRET),
    ("a.json", '{\n  "a": [\n    %s,\n    7\n  ]\n}\n' % NUMBER_SECRET),
    ("a.json", '{"aws_secret_access_key":\n %s}\n' % AWS_DIGITS),
    ("a.json", '{"a": 0.%s, "b": -%s}' % (NUMBER_SECRET, NUMBER_SECRET)),
    ("a.jsonl", '{"id":%s}\n{"kept":"%s"}\n' % (NUMBER_SECRET, GITHUB_TOKEN)),
    ("a.jsonl", f"aws_secret_access_key:\n{AWS_DIGITS}\n"),
    ("a.jsonl", '{"a":1}\n' + "".join(f"{line}\n" for line in PEM) + '{"b":2}\n'),
    ("a.jsonl", '{"k":"' + "\\n".join(PEM) + '"}\n'),
    ("a.jsonl", f'{{"a":["x",{NUMBER_SECRET}]}}\nnot json {GITHUB_TOKEN}\n'),
]


def _is_text_plus_quotes(text: str, out: str) -> bool:
    """Whether *out* is *text* with nothing but quotes and spaces added."""
    position = 0
    for char in out:
        if position < len(text) and char == text[position]:
            position += 1
        elif char not in "'\" ":
            return False
    return position == len(text)


@pytest.mark.parametrize("strategy", ["mask", "hash", "drop"])
def test_the_repair_never_shows_more_than_the_text_redaction(strategy: str) -> None:
    for name, original in SHAPES:
        text = redact_secrets_in_text(original, strategy)
        out = repair.keep_structure(name, original, text)

        shape = (name, original[:60])
        assert _is_text_plus_quotes(text, out), (shape, out)
        assert out.count("\n") == text.count("\n"), (shape, out)
        for secret in SECRETS:
            assert out.count(secret) <= text.count(secret), (shape, out)


def test_a_key_spread_over_lines_of_a_jsonl_output_is_removed(tmp_path: Path) -> None:
    log = tmp_path / "outputs" / "log.jsonl"
    log.parent.mkdir()
    log.write_text('{"a":1}\n' + "".join(f"{line}\n" for line in PEM))

    SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID).scan_and_redact()

    assert not any(line in log.read_text() for line in PEM_BODY)


def test_a_key_written_as_yaml_list_items_is_removed(tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text("key:\n" + "".join(f"- {x}\n" for x in PEM))

    SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID).scan_and_redact()

    assert not any(x in (tmp_path / "capsule.yaml").read_text() for x in PEM_BODY)


@pytest.mark.parametrize(
    ("ref", "content", "secret"),
    [
        ("outputs/x.jsonl", f"aws_secret_access_key:\n{AWS_DIGITS}\n", AWS_DIGITS),
        ("outputs/x.yaml", f"api_key: 0x{HEX_64}\n", HEX_64),
    ],
)
def test_a_masked_number_does_not_come_back(
    tmp_path: Path, ref: str, content: str, secret: str
) -> None:
    path = tmp_path / ref
    path.parent.mkdir()
    path.write_text(content)

    SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID).scan_and_redact()

    after = path.read_text()
    assert secret not in after
    assert str(int(secret, 16)) not in after
    assert "[REDACTED:" in after


@pytest.mark.parametrize("strategy", ["mask", "drop"])
def test_quoting_gives_the_types_back(strategy: str) -> None:
    original = (
        f"a: {GITHUB_TOKEN}\nb:\n- {GITHUB_TOKEN}/dir\n- - x\n  - {GITHUB_TOKEN}\n"
        f"c: see {GITHUB_TOKEN}\n"
    )
    out = repair.keep_structure(
        "a.yaml", original, redact_secrets_in_text(original, strategy)
    )

    loaded: Any = yaml.safe_load(out)
    assert isinstance(loaded["a"], str)
    assert [type(v) for v in loaded["b"]] == [str, list]
    assert isinstance(loaded["c"], str)
    record = '{"id":%s,"all":[1,%s],"kept":7}' % (NUMBER_SECRET, NUMBER_SECRET)
    out = repair.keep_structure(
        "a.jsonl", record, redact_secrets_in_text(record, strategy)
    )
    parsed = json.loads(out)
    assert isinstance(parsed["id"], str)
    assert [type(v) for v in parsed["all"]] == [int, str]
    assert parsed["kept"] == 7


def test_a_large_document_is_left_as_the_text_redaction_wrote_it() -> None:
    original = f"a: {GITHUB_TOKEN}\n" + "b: filler\n" * 20_000
    text = redact_secrets_in_text(original)

    assert len(original) > repair.MAX_REPAIR_CHARS
    assert repair.keep_structure("a.yaml", original, text) == text
    assert redact_structured_text("a.yaml", original) == text


#: A value only its key name gives away, as capsule files write it.
PASSWORD = "Zq9x" + "Kp3m" * 2


@pytest.mark.parametrize(
    "original",
    [
        f"password: {PASSWORD}\n",
        f"api_key: {PASSWORD}\n",
        f"password: {PASSWORD} more\n",
        f"api_key: {PASSWORD} more\nkept: 1\n",
        f"aws_secret_access_key: {AWS_SECRET}\n",
        f"env:\n- name: AWS_SECRET_ACCESS_KEY\n  value: {AWS_SECRET}\n",
        f"a/b:\n  aws_secret_access_key: {AWS_SECRET}\n  c/d: 1\n",
    ],
)
def test_a_value_named_by_its_key_stays_a_string(original: str) -> None:
    out = redact_structured_text("capsule.yaml", original)

    assert PASSWORD not in out and AWS_SECRET not in out
    loaded: Any = yaml.safe_load(out)
    expected: Any = yaml.safe_load(original)
    assert repair._same_types(expected, loaded), out


@pytest.mark.parametrize("name", ["outputs/a.yaml", "env.lock"])
def test_a_parser_that_raises_outside_its_error_types_keeps_the_redacted_text(
    name: str,
) -> None:
    # PyYAML raises OverflowError, not YAMLError, for an escape past the last code point.
    original = 'x: "\\UFFFFFFFF"\nkey: abc\n'
    redacted = 'x: "\\UFFFFFFFF"\nkey: [REDACTED:probe]\n'
    assert repair.keep_structure(name, original, redacted) == redacted


def test_a_string_that_never_ends_is_read_once() -> None:
    text = '"' + '\\"' * 200_000
    assert [m.lastgroup for m in repair._JSON_TOKEN.finditer(text)] == ["open"]


def test_one_unreadable_escape_does_not_stop_the_scan(tmp_path: Path) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    (outputs / "a.yaml").write_text(
        f'x: "\\UFFFFFFFF"\nkey: {GITHUB_TOKEN}\n', encoding="utf-8"
    )
    (outputs / "b.log").write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")

    SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID, all_streams=True).scan_and_redact()

    for name in ("a.yaml", "b.log"):
        assert GITHUB_TOKEN not in (outputs / name).read_text(encoding="utf-8")
