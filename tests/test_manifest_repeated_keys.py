"""A sealed manifest that repeats a key is refused, not read as its last value.

Both YAML and JSON parsers keep the last value of a repeated key and say nothing, so
forged lines put above the real ones of a sealed ``capsule.yaml`` were what a person
read, while ``nova verify`` compared the lines below them and passed.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
import yaml

from novafabric._capsule_manifest import parse_manifest_bytes
from novafabric.trust.novaseal.capsule_verify import capsule_binding

_LARGE = "".join(f"k{i}: value-{i}\n" for i in range(8000))  # over the size libyaml reads


@pytest.mark.parametrize(
    "text",
    [
        "a: 1\nb: 2\n",
        "x: '<<'\ny: {'<<': 1}\n",  # quoted, it is an ordinary key
        "x: {a: 1}\ny: {a: 1}\n",
        _LARGE,
    ],
    ids=["plain", "quoted-merge-mark", "same-key-in-two-mappings", "large"],
)
def test_a_manifest_without_a_repeated_key_is_read(text: str) -> None:
    raw = text.encode()
    assert parse_manifest_bytes("capsule.yaml", raw, unique_keys=True) == parse_manifest_bytes(
        "capsule.yaml", raw
    )


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("capsule.yaml", "status: forged\nstatus: success\n"),
        ("capsule.yaml", "x:\n  - {a: 1, a: 2}\n"),
        ("capsule.yaml", "a: 1\n'a': 2\n"),
        ("capsule.yaml", "k5: forged\n" + _LARGE),
        ("capsule.json", '{"a": {"b": 1, "b": 2}}'),
    ],
    ids=["top-level", "nested", "quoted", "large", "json"],
)
def test_a_repeated_key_is_refused_when_asked(name: str, text: str) -> None:
    raw = text.encode()
    with pytest.raises((ValueError, yaml.YAMLError), match="repeated key"):
        parse_manifest_bytes(name, raw, unique_keys=True)
    assert isinstance(parse_manifest_bytes(name, raw), dict)  # other readers are unchanged


def test_a_refused_manifest_is_refused_again_from_the_parse_cache() -> None:
    raw = b"a: 1\na: 2\n"
    assert parse_manifest_bytes("capsule.yaml", raw) == {"a": 2}
    for _ in range(2):
        with pytest.raises(yaml.YAMLError):
            parse_manifest_bytes("capsule.yaml", raw, unique_keys=True)


def _envelope(manifest: dict[str, object]) -> bytes:
    """An unsigned envelope: the binding compares payload and files, not signatures."""
    return json.dumps(
        {
            "payloadType": "application/vnd.novafabric.capsule+json",
            "payload": base64.b64encode(json.dumps(manifest).encode()).decode(),
            "signatures": [],
        }
    ).encode()


def test_the_binding_refuses_forged_lines_above_the_sealed_ones(tmp_path: Path) -> None:
    signed = {"run_id": "run-1", "status": "success", "evidence_digests": {}}
    manifest = tmp_path / "capsule.yaml"
    manifest.write_text(yaml.safe_dump(signed))
    assert capsule_binding(tmp_path, _envelope(signed)).ok

    manifest.write_text("status: failure\n" + yaml.safe_dump(signed))
    binding = capsule_binding(tmp_path, _envelope(signed))

    assert not binding.ok
    assert any("repeated key" in reason for reason in binding.failure_reasons())


@pytest.mark.parametrize(
    "text",
    [
        "<<: {status: forged}\nstatus: success\n",
        "status: success\n<<: {status: forged}\n",
        "x: &m {a: 1}\ny:\n  <<: *m\n",
        "<<: {k5: forged}\n" + _LARGE,
        "!!merge x: {a: 1}\n",
    ],
    ids=["above", "below", "alias", "large", "explicit-tag"],
)
def test_a_merge_key_is_refused_when_asked(text: str) -> None:
    raw = text.encode()
    with pytest.raises(yaml.YAMLError, match="merge key"):
        parse_manifest_bytes("capsule.yaml", raw, unique_keys=True)
    assert isinstance(parse_manifest_bytes("capsule.yaml", raw), dict)


def test_the_binding_refuses_a_merge_line_added_to_the_sealed_manifest(tmp_path: Path) -> None:
    signed = {"run_id": "run-1", "status": "success", "evidence_digests": {}}
    manifest = tmp_path / "capsule.yaml"
    manifest.write_text("<<: {status: forged}\n" + yaml.safe_dump(signed))

    binding = capsule_binding(tmp_path, _envelope(signed))

    assert not binding.ok
    assert any("merge key" in reason for reason in binding.failure_reasons())
