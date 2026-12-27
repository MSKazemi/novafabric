"""A password in ``capsule.yaml`` is masked however the manifest holds it.

The rules read one string, or the line ``key: value``. A password in a list, under a
``value`` field or in a wrapper met neither, so it was sealed as written.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric import _fast_yaml
from novafabric.capture import finalize, secrets
from novafabric.capture.capsule import CapsuleWriter

RUN_ID = "01AAAAAAAAAAAAAAAAAAAAAAAA"
_SHAPED = "x9abc" + "12345"

_HELD: dict[str, dict[str, Any]] = {
    "a list": {"password": [_SHAPED]},
    "a list in a list": {"password": [[_SHAPED]]},
    "a list under a plural key": {"passwords": [_SHAPED]},
    "a list under an upper-case plural key": {"PASSWORDS": [_SHAPED]},
    "a list under an upper-case plural variable": {"DB_PASSWORDS": [_SHAPED]},
    "a list under a longer name": {"DB_PASSWORD": ["first", _SHAPED]},
    "double quotes around": {"password": f'"{_SHAPED}"'},
    "single quotes around": {"password": f"'{_SHAPED}'"},
    "backticks around": {"passwd": f"`{_SHAPED}`"},
    "a leading space": {"password": f" {_SHAPED}"},
    "a leading new line": {"passphrase": f"\n{_SHAPED}"},
    "a leading brace and space": {"password": "{ " + _SHAPED + " }"},
    "a brace and quotes": {"password": '{"' + _SHAPED + '"}'},
    "a value field": {"password": {"value": _SHAPED}},
    "a Value field": {"password": {"Value": _SHAPED}},
    "a list in a value field": {"password": {"value": [_SHAPED]}},
    "a value field in a list": {"passwords": [{"value": _SHAPED}]},
    "a name and value pair": {"name": "DB_PASSWORD", "value": _SHAPED},
    "a value before its name": {"value": _SHAPED, "name": "password"},
    "a key and value pair": {"Key": "db_passwd", "Value": _SHAPED},
    "pairs in an env list": {"env": [{"name": "DB_PASSWORD", "value": f" {_SHAPED}"}]},
}


def _scanner(tmp_path: Path) -> secrets.SecretScannerV0:
    return secrets.SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID)


@pytest.mark.parametrize("case", sorted(_HELD))
def test_a_held_password_is_masked(tmp_path: Path, case: str) -> None:
    scanner = _scanner(tmp_path)
    original = {"extensions": _HELD[case]}

    redacted, target, findings = scanner.redact_manifest(original)

    text = scanner.assert_manifest_clean(redacted)
    assert _SHAPED not in text
    assert "[REDACTED:password-field]" in text
    assert "password-field" in {f["rule_id"] for f in findings}
    # A person chose the value: no plain digest of the text that held it is kept.
    plain = hashlib.sha256(_fast_yaml.dump(original).encode()).hexdigest()
    assert target["hash_before_redaction"] != f"sha256:{plain}"

    again, _, more = scanner.redact_manifest(redacted)
    assert again == redacted and not more


def test_a_list_beside_a_value_the_gate_refuses_is_masked_too(tmp_path: Path) -> None:
    other = "k7def" + "67890"
    manifest = {"a": {"password": _SHAPED + "} "}, "b": {"password": [other]}}

    redacted, _, _ = _scanner(tmp_path).redact_manifest(manifest)

    assert _SHAPED not in str(redacted) and other not in str(redacted)


_KEPT: dict[str, dict[str, Any]] = {
    "a tool schema": {"password": {"type": "string", "description": "the sign-in word2"}},
    "required names": {"password": ["required", "optional"]},
    "a short value": {"password": [" ab1"]},
    "letters only": {"password": [" unchanged-word"]},
    "a reference": {"password": {"value": "vault:kv/team1/db"}},
    "a path": {"passwords": ["/run/secrets1/db"]},
    "another name": {"name": "DB_HOST", "value": _SHAPED},
    "a list of token names": {"token": [_SHAPED]},
    "a flag": {"password": {"value": True, "length": 12}},
}


@pytest.mark.parametrize("case", sorted(_KEPT))
def test_what_is_no_password_is_kept(tmp_path: Path, case: str) -> None:
    redacted, _, findings = _scanner(tmp_path).redact_manifest({"extensions": _KEPT[case]})

    assert redacted == {"extensions": _KEPT[case]}
    assert findings == []


def test_a_sealed_capsule_holds_none_of_the_shapes(tmp_path: Path) -> None:
    manifest = {
        "run_id": RUN_ID,
        "status": "success",
        "command": [],
        "extensions": {f"x.example{i}": _HELD[case] for i, case in enumerate(sorted(_HELD))},
    }
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()

    result = finalize.finalize_in_process_capsule(
        writer.capsule_dir, manifest, run_id=RUN_ID, writer=writer
    )

    stored = yaml.safe_load((writer.capsule_dir / "capsule.yaml").read_text())
    assert "finalization_error" not in (stored.get("metadata") or {})
    assert "manifest gate" not in (result.unsealed_reason or "")
    assert [
        p.name for p in tmp_path.rglob("*") if p.is_file() and _SHAPED.encode() in p.read_bytes()
    ] == []


@pytest.mark.parametrize("value", ["{" + _SHAPED, f"`{_SHAPED}`", _SHAPED + "}"])
def test_no_plain_digest_stays_for_a_password_field_the_line_does_not_name(
    tmp_path: Path, value: str
) -> None:
    original = {"extensions": {"password": value}}

    redacted, target, findings = _scanner(tmp_path).redact_manifest(original)

    assert _SHAPED not in str(redacted)
    # Under the field rule, or the line rule where that one reads the value too.
    assert {f["rule_id"] for f in findings} & {"password-field", "named-secret-value"}
    plain = hashlib.sha256(_fast_yaml.dump(original).encode()).hexdigest()
    assert target["hash_before_redaction"] != f"sha256:{plain}"
