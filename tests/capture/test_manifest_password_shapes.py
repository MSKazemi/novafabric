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


#: A value no rule reads on its own, and one cookie header that holds it.
_COOKIE = "sessionid=" + _SHAPED

_NAMED_PAIRS: dict[str, Any] = {
    "a variable ending in _PASS": {"name": "DB_PASS", "value": _SHAPED},
    "a variable ending in _PWD": {"Name": "ROOT_PWD", "Value": _SHAPED},
    "a signing key": {"name": "JWT_SIGNING_KEY", "value": _SHAPED},
    "an account key": {"name": "AccountKey", "value": _SHAPED},
    "a key and value pair": {"key": "SMTP_PASS", "value": _SHAPED},
    "an env list": {"env": [{"name": "DB_PASS", "value": _SHAPED}]},
    "a cookie header": {"name": "Cookie", "value": _COOKIE},
    "a set-cookie header": {"name": "Set-Cookie", "value": _COOKIE + "; Path=/; HttpOnly"},
    "a list under a cookie header": {"name": "cookie", "value": [_COOKIE]},
    "a second cookie": {"name": "Cookie", "value": "theme=dark; " + _COOKIE},
    "a list of two": ["password", _SHAPED],
    "a list of two with an api key": ["X-API-Key", _SHAPED],
    "a list of header pairs": [["Accept", "text/html"], ["Set-Cookie", _COOKIE]],
    "a pair under a key called command": {"command": {"name": "DB_PASS", "value": _SHAPED}},
}


@pytest.mark.parametrize("case", sorted(_NAMED_PAIRS))
def test_the_value_of_a_secret_named_pair_is_masked(tmp_path: Path, case: str) -> None:
    scanner = _scanner(tmp_path)
    original = {"extensions": {"x.example": _NAMED_PAIRS[case]}}

    redacted, target, findings = scanner.redact_manifest(original)

    assert _SHAPED not in scanner.assert_manifest_clean(redacted)
    assert findings
    plain = hashlib.sha256(_fast_yaml.dump(original).encode()).hexdigest()
    assert target["hash_before_redaction"] != f"sha256:{plain}"
    # The finalization-failure path masks the same, and a second pass changes nothing.
    assert _SHAPED not in str(secrets.mask_named_values(original))
    assert scanner.redact_manifest(redacted)[0] == redacted


_ORDINARY_PAIRS: dict[str, Any] = {
    "a host": {"name": "DB_HOST", "value": _SHAPED},
    "the working directory": {"name": "PWD", "value": "/home/u1/project1"},
    "no underscore before pwd": {"name": "OLDPWD", "value": _SHAPED},
    "no underscore before pass": {"name": "BYPASS", "value": _SHAPED},
    "a lower-case word": {"name": "DB_PASS", "value": "release-key"},
    "a reference": {"name": "DB_PASS", "value": "vault:kv/team1/db"},
    "a variable": {"name": "DB_PASS", "value": "$DB_PASSWORD_1"},
    "a path": {"name": "DB_PASS", "value": "/run/secrets1/db"},
    "a number": {"name": "DB_PASS", "value": "12345678"},
    "a short cookie": {"name": "Cookie", "value": "theme=dark"},
    "a name that only starts with cookie": {"name": "cookie_policy", "value": _SHAPED},
    "another name": {"name": "AccountName", "value": _SHAPED},
    "field names that repeat": ["password", "password2"],
    "field names": ["password", "username"],
    "a flag and its value": ["--token", "x"],
    "three items": ["password", _SHAPED, "more"],
    "a sentence before a value": ["the password", _SHAPED],
    "a short cookie in a list": ["Cookie", "theme=dark"],
    "a field with a digit": ["password", "email_address2"],
    "a checksum tool": ["password", "sha256sum1"],
    "a rule": ["password", "min_length_8"],
    "a tokeniser": ["token", "char-level1"],
    "a model": ["token", "sentence2vec"],
    "a versioned model": ["token", "unigram-v3"],
    "a task": ["Token", "Classification2"],
    "a secret type": ["secret", "kubernetes.io/tls-v1"],
    "a secret policy": ["secret", "rotation-90d-policy"],
}


@pytest.mark.parametrize("case", sorted(_ORDINARY_PAIRS))
def test_an_ordinary_pair_is_kept(tmp_path: Path, case: str) -> None:
    original = {"extensions": {"x.example": _ORDINARY_PAIRS[case]}}

    redacted, _, findings = _scanner(tmp_path).redact_manifest(original)

    assert redacted == original
    assert findings == []


@pytest.mark.parametrize("value", [_SHAPED, "Summer" + "2027", "hunter" + "22", "a8f3" + "k2m9q7"])
def test_a_secret_in_a_list_of_two_that_is_no_identifier_is_masked(
    tmp_path: Path, value: str
) -> None:
    original = {"extensions": {"x.example": ["password", value]}}

    redacted, _, findings = _scanner(tmp_path).redact_manifest(original)

    assert value not in str(redacted)
    assert findings


def test_a_command_of_two_words_is_not_read_as_a_pair(tmp_path: Path) -> None:
    original = {"command": ["token", _SHAPED]}

    redacted, _, _ = _scanner(tmp_path).redact_manifest(original)

    assert redacted == original
