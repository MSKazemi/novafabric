"""The rest of a value is masked when another rule takes only its start (pack 0.15.3).

``password=<hex>-<rest>``: the hex run is masked as a key by its shape, and the rest of
the value stayed. The same for ``Bearer <id>:<secret>``. Every value here is synthetic.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
    scan_text_rule_ids,
)
from novafabric.support_bundle._redact import mask_record_text, redact_line

#: Built from pieces: no scanner takes them for real credentials.
_REST = "Zq9x" + "Placehold3r"
_HEX = "0123456789abcdef"
_UPPER = _HEX.upper()
_GITHUB = "ghp_" + "NOTAREAL0token1value2for3tests4only5"


@pytest.mark.parametrize("line", [
    f"password={_HEX * 4}-{_REST}",
    f"novafabric.password={_HEX * 4}-{_REST}",
    f"novafabric.password={_UPPER * 2}-{_REST}",
    f"novafabric.password={_UPPER * 2}01234567-{_REST}",
    f"client_secret: {_HEX * 4}.{_REST}",
    f"api_key={_GITHUB}-{_REST}",
    f"token:={_HEX * 4}-{_REST}",
    f"retry with password={_HEX * 4}-{_REST} failed",
    f"Bearer {_HEX}:{_REST}",
    f"Bearer {_HEX * 4}:{_REST}",
    f"Authorization: Bearer {_HEX}:{_REST}",
])
def test_no_part_of_the_value_stays(line: str) -> None:
    out = redact_secrets_in_text(line)
    assert _REST not in out, out
    assert redact_secrets_in_text(out) == out
    assert _REST not in redact_json_strings({"note": [line]})["note"][0]
    for mask in (redact_line, mask_record_text):
        assert _REST not in mask(line), mask.__name__


def test_one_marker_stands_for_the_value_in_a_line_as_in_a_structure() -> None:
    line = f"password={_HEX * 4}-{_REST}"
    masked = "password=[REDACTED:named-secret-value]"
    assert redact_secrets_in_text(line) == masked
    assert redact_json_strings({"note": line}) == {"note": masked}
    assert scan_text_rule_ids(line) == ["together-api-key", "named-secret-value"]


def test_the_finding_and_the_stored_line_agree(tmp_path: Path) -> None:
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id="01HX0000000000000000000000")
    manifest = {"command": ["t", f"password={_HEX * 4}-{_REST}"]}
    redacted, target, findings = scanner.redact_manifest(manifest)
    assert _REST not in redacted["command"][1]
    assert sorted(f["rule_id"] for f in findings) == ["named-secret-value", "together-api-key"]
    assert target["findings_count"] == 2
    again, _, none = scanner.redact_manifest(redacted)
    assert again == redacted and none == []


@pytest.mark.parametrize(("line", "expected"), [
    (f"password={_HEX * 4}", "password=[REDACTED:together-api-key]"),
    (f"password={_HEX * 4}.", "password=[REDACTED:together-api-key]."),
    (f"token={_HEX * 4}-v2 ok", "token=[REDACTED:together-api-key]-v2 ok"),
    (f"blob {_HEX * 4}-{_REST}", f"blob [REDACTED:together-api-key]-{_REST}"),
    (f"Bearer {_HEX}: rejected", "Bearer [REDACTED:bearer-token]: rejected"),
    (f"https://x-access-token:{_GITHUB}@git.example/repo",
     "https://x-access-token:[REDACTED:github-token]@git.example/repo"),
])
def test_text_that_holds_no_rest_of_a_value_is_left(line: str, expected: str) -> None:
    assert redact_secrets_in_text(line) == expected


def test_a_name_after_a_bearer_token_keeps_its_own_value() -> None:
    out = redact_secrets_in_text(f"Bearer {_HEX}:db_password={_REST}")
    assert out == "Bearer [REDACTED:bearer-token]:db_password=[REDACTED:named-secret-value]"


@pytest.mark.parametrize("unit", [
    f"password={_HEX * 4}-", f"password={_HEX * 4}-ab.", f"Bearer {_HEX}:",
    "password=[REDACTED:x]-", "Bearer a1:",
])
def test_the_time_for_a_long_line_is_bounded(unit: str) -> None:
    def seconds(text: str) -> float:
        began = time.process_time()
        redact_secrets_in_text(text)
        return time.process_time() - began

    line = unit * (200_000 // len(unit))
    small = min(seconds(line[: len(line) // 8]) for _ in range(3))
    assert seconds(line) < 24 * small + 1
