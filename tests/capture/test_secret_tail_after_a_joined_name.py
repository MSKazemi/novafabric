"""A secret name joined to a hex run by ``_`` keeps no tail (pack 0.15.4).

``password_<hex>-<secret>``, as a flattened key name writes it: the hex run was masked, by
its shape or as an identifier in a name, and what followed it stayed. Every value here is
synthetic.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_record_line,
    redact_secrets_in_text,
)
from novafabric.otel.content_gate import NameScan, without_identifiers

#: Built from pieces: no scanner takes them for real credentials.
_REST = "Zq9x" + "Placehold3r"
_HEX = "0123456789abcdef"
_UPPER = _HEX.upper()
_RUNS = {
    "hex16": _HEX,
    "upper32": _UPPER * 2,
    "upper40": _UPPER * 2 + "01234567",
    "hex64": _HEX * 4,
}


@pytest.mark.parametrize("form", [
    "password_{run}-{rest}",
    "novafabric.password_{run}-{rest}",
    "api_key_{run}:{rest}",
    "client_secret_{run}-{rest}",
    "novafabric.password={run}-{rest}",
    "Bearer {run}:{rest}",
])
@pytest.mark.parametrize("run", list(_RUNS.values()), ids=list(_RUNS))
def test_no_part_of_the_tail_stays(form: str, run: str) -> None:
    text = form.format(run=run, rest=_REST)
    for out in (
        redact_secrets_in_text(text),
        redact_record_line(text),
        without_identifiers(redact_secrets_in_text(text), NameScan()),
        without_identifiers(text, NameScan()),
        str(redact_json_strings({text: "x"})),
        str(redact_json_strings({"note": [text]})),
    ):
        # A name that holds no identifier is searched by its caller, not here.
        if out != text or run != _HEX:
            assert _REST not in out, out
    out = redact_secrets_in_text(text)
    assert _REST not in out, out
    assert redact_secrets_in_text(out) == out


def test_one_marker_stands_for_the_hex_and_its_tail() -> None:
    masked = "password_[REDACTED:named-secret-value]"
    for run in _RUNS.values():
        line = f"password_{run}-{_REST}"
        assert redact_secrets_in_text(line) == masked
        assert redact_json_strings({"note": line}) == {"note": masked}


def test_the_finding_and_the_stored_line_agree(tmp_path: Path) -> None:
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id="01HX0000000000000000000000")
    manifest = {"command": ["t", f"password_{_HEX * 4}-{_REST}"]}
    redacted, _, findings = scanner.redact_manifest(manifest)
    assert _REST not in redacted["command"][1]
    assert sorted(f["rule_id"] for f in findings) == ["named-secret-value", "together-api-key"]
    again, _, none = scanner.redact_manifest(redacted)
    assert again == redacted and none == []


@pytest.mark.parametrize(("line", "expected"), [
    (f"password_{_HEX}", f"password_{_HEX}"),
    (f"password_{_HEX * 4}", "password_[REDACTED:together-api-key]"),
    (f"secret_{_HEX}-v2", f"secret_{_HEX}-v2"),
    (f"password_{_HEX}.json", f"password_{_HEX}.json"),
    ("password_reset-token-page2", "password_reset-token-page2"),
    (f"password_0123abcd-{_REST}", f"password_0123abcd-{_REST}"),
    (f"blob_{_HEX}-{_REST}", f"blob_{_HEX}-{_REST}"),
])
def test_a_name_that_holds_no_tail_is_left(line: str, expected: str) -> None:
    assert redact_secrets_in_text(line) == expected


@pytest.mark.parametrize("unit", [
    f"password_{_HEX}-", f"password_{_HEX}", f"token_{_HEX}:ab.", "password_[REDACTED:x]-",
])
def test_the_time_for_a_long_line_is_bounded(unit: str) -> None:
    def seconds(text: str) -> float:
        began = time.process_time()
        redact_secrets_in_text(text)
        return time.process_time() - began

    line = unit * (200_000 // len(unit))
    small = min(seconds(line[: len(line) // 8]) for _ in range(3))
    assert seconds(line) < 24 * small + 1


#: No four letters or digits stand in a row in it.
_BROKEN_UP = "Zq7-kPm.9x" + "_Rt2+Lw8"


def test_the_guide_says_a_rest_without_four_characters_in_a_row_is_kept() -> None:
    """Such a rest reads as an ending like ``-v2``, which has to stay."""
    for line in (f"password_{_HEX * 4}-{_BROKEN_UP}", f"api_key={_HEX * 4}:{_BROKEN_UP}"):
        assert _BROKEN_UP in redact_secrets_in_text(line)
    faq = Path(__file__).resolve().parents[2] / "docs" / "faq.md"
    text = " ".join(faq.read_text(encoding="utf-8").split())
    assert "no four letters or digits stand in a row" in text
