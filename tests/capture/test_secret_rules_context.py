"""Rule matching in serialized streams and in structures.

Every value here is fabricated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.secrets import SecretScannerV0, redact_json_strings

GITHUB = "ghp_" + "A1" * 18
AWS_ID = "AKIA" + "ABCDEFGHIJKLMNOP"
AWS_SECRET = "abcDEF123/" * 3 + "abcDEF123+"
ALNUM40 = "Zz9" * 13 + "Q"
RUN_ID = "01HZZZZZZZZZZZZZZZZZZZZZZZ"


def _scan_lines(capsule: Path, values: list[str]) -> list[str]:
    path = capsule / "tool-calls.jsonl"
    path.write_text("".join(json.dumps({"o": v}) + "\n" for v in values))
    SecretScannerV0(capsule, RUN_ID).scan_and_redact()
    return path.read_text().splitlines()


@pytest.mark.parametrize("before", ["\n", "\t", "\r", "\b", "\f", "é"])
@pytest.mark.parametrize("secret", [GITHUB, AWS_ID, ALNUM40, "ab3" * 21 + "f"])
def test_rules_in_a_serialized_line(
    tmp_path: Path, before: str, secret: str
) -> None:
    (line,) = _scan_lines(tmp_path, ["x" + before + secret])
    assert secret not in line
    value = json.loads(line)["o"]
    assert value.startswith("x" + before + "[REDACTED:")


@pytest.mark.parametrize(
    "value",
    [
        "x\n" + ALNUM40[:39],  # the escape letter completes a 40-character run
        "x\t" + ALNUM40[:31],  # ... and a 32-character one
        "x’" + ALNUM40[:35],  # ’ + 35 = 40
        "x’" + "ab3" * 20,  # 4 hex digits of the escape + 60 = 64
    ],
)
def test_replacement_keeps_the_line_parseable(tmp_path: Path, value: str) -> None:
    (line,) = _scan_lines(tmp_path, [value])
    assert json.loads(line)["o"].startswith(value[:2] + "[REDACTED:")


@pytest.mark.parametrize(
    "manifest",
    [
        {"command": ["aws", "--aws-secret-access-key", AWS_SECRET]},
        {"env": {"AWS_SECRET_ACCESS_KEY": AWS_SECRET}},
        {"env": {"SecretAccessKey": AWS_SECRET}},
    ],
)
def test_named_rules_in_a_structure(
    tmp_path: Path, manifest: dict[str, Any]
) -> None:
    scanner = SecretScannerV0(tmp_path, RUN_ID)
    redacted, _target, findings = scanner.redact_manifest(manifest)
    assert AWS_SECRET not in json.dumps(redacted)
    assert findings
    assert AWS_SECRET not in scanner.assert_manifest_clean(redacted)
    assert AWS_SECRET not in json.dumps(redact_json_strings(manifest))


@pytest.mark.parametrize("separators", [(",", ":"), (", ", ": ")])
def test_named_rules_in_a_command_stream(
    tmp_path: Path, separators: tuple[str, str]
) -> None:
    path = tmp_path / "trace.jsonl"
    argv = ["aws", "--aws-secret-access-key", AWS_SECRET]
    path.write_text(json.dumps({"command": argv}, separators=separators) + "\n")
    SecretScannerV0(tmp_path, RUN_ID).scan_and_redact()
    assert json.loads(path.read_text())["command"] == [
        *argv[:2],
        "[REDACTED:aws-secret-access-key]",
    ]


@pytest.mark.parametrize("code", ["\x1b[m", "\x1b[0m", "\x1b[32m", "\x1b[1;32m", "\x1b[38;5;208m"])
@pytest.mark.parametrize("secret", [GITHUB, AWS_ID, ALNUM40])
def test_rules_next_to_a_terminal_colour_code(tmp_path: Path, code: str, secret: str) -> None:
    (line,) = _scan_lines(tmp_path, [code + secret])
    assert json.loads(line)["o"].startswith(code + "[REDACTED:")
    stdout = tmp_path / "outputs" / "stdout.txt"
    stdout.parent.mkdir()
    stdout.write_text(code + secret + "\x1b[0m\n")
    SecretScannerV0(tmp_path, RUN_ID).scan_and_redact()
    assert secret not in stdout.read_text()
