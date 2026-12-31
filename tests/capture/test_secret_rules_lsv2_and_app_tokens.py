"""LangSmith ``lsv2_`` keys and GitHub installation tokens of the ``ghs_<app id>_<JWT>`` form.

Every value is made up and built from pieces, so that no scanner of a hosting service
takes this file for a leak.
"""

from __future__ import annotations

import json

import pytest

from novafabric.capture.secrets import redact_secrets_in_text, scan_text_rule_ids
from novafabric.support_bundle._redact import redact_line

BODY = "0f1e2d3c4b5a69788796a5b4c3d2e1f0" + "_" + "9a8b7c6d5e"
LANGSMITH = ["lsv2" + "_" + kind + "_" + BODY for kind in ("pt", "sk", "tr")]
SIGNATURE = "NOTREALsignature" * 4
APP_TOKEN = (
    "ghs" + "_" + "123456" + "_" + "eyJ" + "hbGciOiJSUzI1NiJ9" + "."
    + "eyJ" + "pc3MiOiJmYWtlIn0" + "." + SIGNATURE
)
LONG_APP_ID = APP_TOKEN.replace("123456", "1234567890123456789")

CASES = [(key, "langsmith-api-key") for key in LANGSMITH] + [
    (APP_TOKEN, "github-app-installation-token"),
    (LONG_APP_ID, "github-app-installation-token"),
]


def _forms(value: str) -> list[str]:
    return [
        value,
        f"the call failed for {value}.",
        f"Authorization: token {value}",
        json.dumps({"value": value}),
        f"GH_APP={value}",
    ]


@pytest.mark.parametrize(("value", "rule_id"), CASES)
def test_the_capture_scan_masks_the_whole_value(value: str, rule_id: str) -> None:
    assert rule_id in scan_text_rule_ids(value)
    for text in _forms(value):
        masked = redact_secrets_in_text(text)
        for piece in (value, BODY, SIGNATURE, "eyJ" + "pc3MiOiJmYWtlIn0"):
            assert piece not in masked, text


@pytest.mark.parametrize(("value", "rule_id"), CASES)
def test_the_support_bundle_masks_the_whole_value(value: str, rule_id: str) -> None:
    for text in _forms(value):
        masked = redact_line(text)
        for piece in (value, BODY, SIGNATURE, "eyJ" + "pc3MiOiJmYWtlIn0"):
            assert piece not in masked, text


@pytest.mark.parametrize("text", ["lsv2_pt_short", "the lsv2_ prefix", "ghs_123456_eyJ"])
def test_a_bare_prefix_is_left_alone(text: str) -> None:
    assert redact_secrets_in_text(text) == text
    assert redact_line(text) == text
