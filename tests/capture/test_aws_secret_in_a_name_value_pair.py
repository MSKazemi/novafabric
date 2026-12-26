"""``{"name": "AWS_SECRET_ACCESS_KEY", "value": …}`` is masked (pack 0.15.4).

Tool arguments, container definitions and Kubernetes manifests name a variable and give
its value in two fields. Every value here is synthetic.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
)

#: Built from pieces, 40 characters with ``/`` and ``+``: only the AWS rule can know it.
_VALUE = "Ab3dEf6hIj/+" * 3 + "Kl8m"
_NAME = "AWS_SECRET_" + "ACCESS_KEY"
_PAIR = {"name": _NAME, "value": _VALUE}
_MARKER = "[REDACTED:aws-secret-access-key]"


@pytest.mark.parametrize("text", [
    json.dumps(_PAIR),
    json.dumps(_PAIR, separators=(",", ":")),
    json.dumps(_PAIR, indent=2),
    json.dumps({"arguments": json.dumps(_PAIR)}),
    json.dumps({"arguments": json.dumps({"env": [_PAIR]}, indent=2)}),
    json.dumps({"Name": _NAME, "Value": _VALUE}),
    f"env:\n  - name: {_NAME}\n    value: {_VALUE}\n",
    f'env:\n  - name: {_NAME}\n    value: "{_VALUE}"\n',
    json.dumps({"content": f"- name: {_NAME}\n  value: {_VALUE}"}),
])
def test_the_value_of_the_pair_is_masked_in_text(text: str) -> None:
    out = redact_secrets_in_text(text)
    assert _VALUE not in out and _VALUE.replace("/", "\\/") not in out, out
    assert _MARKER in out
    assert redact_secrets_in_text(out) == out


@pytest.mark.parametrize("record", [
    _PAIR,
    {"env": [_PAIR]},
    {"Name": _NAME, "Value": _VALUE},
    {"name": "PROD_" + _NAME, "value": _VALUE},
])
def test_the_structure_is_masked_as_its_stored_line_is(record: dict[str, object]) -> None:
    shown = redact_json_strings(record)
    assert _VALUE not in json.dumps(shown)
    assert shown == json.loads(redact_secrets_in_text(json.dumps(record)))


def test_no_capsule_file_keeps_the_value(tmp_path: Path) -> None:
    record = {"tool": "deploy", "arguments": _PAIR, "raw": json.dumps(_PAIR)}
    (tmp_path / "tool-calls.jsonl").write_text(json.dumps(record) + "\n")
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id="01HX0000000000000000000000")
    scanner.scan_and_redact()
    assert _VALUE not in (tmp_path / "tool-calls.jsonl").read_text()
    redacted, _, _ = scanner.redact_manifest({"params": {"env": [_PAIR]}})
    assert _VALUE not in json.dumps(redacted)


@pytest.mark.parametrize("record", [
    {"name": "AWS_REGION", "value": _VALUE},
    {"name": _NAME, "valueFrom": {"secretKeyRef": {"name": "aws", "key": "secret"}}},
    {"name": _NAME, "value": ""},
    {"name": _NAME, "value": "vault:kv/data/aws"},
    {"name": _NAME, "description": "value of the key", "default": None},
])
def test_a_pair_that_holds_no_secret_is_left(record: dict[str, object]) -> None:
    assert redact_secrets_in_text(json.dumps(record)) == json.dumps(record)
    assert redact_json_strings(record) == record


@pytest.mark.parametrize("unit", [
    f'{_NAME}", "value": ', f"{_NAME} value: ", f'{_NAME}"value":"', f"{_NAME} " + "value:" * 8,
])
def test_the_time_for_a_long_line_is_bounded(unit: str) -> None:
    def seconds(text: str) -> float:
        began = time.process_time()
        redact_secrets_in_text(text)
        return time.process_time() - began

    line = unit * (200_000 // len(unit))
    small = min(seconds(line[: len(line) // 8]) for _ in range(3))
    assert seconds(line) < 24 * small + 1
