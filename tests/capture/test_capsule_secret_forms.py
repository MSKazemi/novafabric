"""Secret forms that the capsule rules read (pack 0.15.7).

A value under a secret name in a list, an object or a name and value pair; the proof of a
value that only its name marks; a camel-case key in JSON; a ``Bearer`` token split by an
apostrophe; an ``sk-`` key split by one; and a flag after a written line break in a shell
command line.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric import _fast_yaml
from novafabric.capture import finalize, secrets
from novafabric.capture.capsule import CapsuleWriter

RUN_ID = "01AAAAAAAAAAAAAAAAAAAAAAAA"
#: Built from two pieces: a literal that looks like a key is refused on push.
_SHAPED = "x9abc" + "12345"


def _scanner(tmp_path: Path) -> secrets.SecretScannerV0:
    return secrets.SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID)


def _plain(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_fast_yaml.dump(value).encode()).hexdigest()


# ── a secret name holds its value in any shape ──

_HELD: dict[str, dict[str, Any]] = {
    "env name and value": {"env": [{"name": "API_TOKEN", "value": _SHAPED}]},
    "value before name": {"value": _SHAPED, "name": "CLIENT_SECRET"},
    "a key and value pair": {"Key": "api_key", "Value": _SHAPED},
    "a token object": {"token": {"a": _SHAPED}},
    "a token list": {"token": [_SHAPED]},
    "a secret list in a list": {"secret": [[_SHAPED]]},
    "an object in a list": {"access_token": [{"a": _SHAPED}]},
    "a password object": {"password": {"a": _SHAPED}},
}


@pytest.mark.parametrize("case", sorted(_HELD))
def test_a_value_held_under_a_secret_name_is_masked(tmp_path: Path, case: str) -> None:
    scanner = _scanner(tmp_path)
    original = {"extensions": _HELD[case]}

    redacted, target, findings = scanner.redact_manifest(original)

    assert _SHAPED not in scanner.assert_manifest_clean(redacted)
    assert findings
    assert target["hash_before_redaction"] != _plain(original)
    again, _, more = scanner.redact_manifest(redacted)
    assert again == redacted and not more


_KEPT: dict[str, dict[str, Any]] = {
    "a paging token": {"next_token": [_SHAPED]},
    "a count": {"maxTokens": [_SHAPED]},
    "an id": {"tokenId": {"a": _SHAPED}},
    "a token schema": {"token": {"type": "string", "description": "the sign-in word2"}},
    "a reference": {"token": {"a": "vault:kv/team1/db"}},
    "short and plain": {"secret": ["required", "ab1"]},
    "another name": {"name": "DB_HOST", "value": _SHAPED},
}


@pytest.mark.parametrize("case", sorted(_KEPT))
def test_what_no_secret_name_holds_is_kept(tmp_path: Path, case: str) -> None:
    redacted, _, findings = _scanner(tmp_path).redact_manifest({"extensions": _KEPT[case]})

    assert redacted == {"extensions": _KEPT[case]}
    assert findings == []


@pytest.mark.parametrize(
    "manifest",
    [
        {"command": ["p", "client_secret:", _SHAPED]},
        {"command": ["p", "api_key:", _SHAPED]},
        {"extensions": {"x": ["password:", _SHAPED]}},
    ],
)
def test_no_plain_digest_of_a_value_only_the_item_before_it_names(
    tmp_path: Path, manifest: dict[str, Any]
) -> None:
    redacted, target, findings = _scanner(tmp_path).redact_manifest(manifest)

    assert _SHAPED not in str(redacted)
    assert findings
    assert target["hash_before_redaction"] != _plain(manifest)


@pytest.mark.parametrize("key", ["token", "api_key", "client_secret"])
def test_a_manifest_masks_a_value_under_a_plain_secret_key(tmp_path: Path, key: str) -> None:
    """A JSON record keeps a bare ``token``; the manifest, stored as ``key: value``, may not."""
    scanner = _scanner(tmp_path)
    manifest = {"extensions": {key: _SHAPED}}

    redacted, target, findings = scanner.redact_manifest(manifest)

    assert _SHAPED not in scanner.assert_manifest_clean(redacted)
    assert findings
    assert target["hash_before_redaction"] != _plain(manifest)


def test_a_sealed_capsule_holds_none_of_the_values(tmp_path: Path) -> None:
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


# ── a camel-case or compound credential key ──

_CREDENTIAL_KEYS = [
    "accessToken", "clientSecret", "refreshToken", "idToken", "authToken", "sessionToken",
    "bearerToken", "apiToken", "access_token", "client_secret", "refresh-token", "AppSecret",
    "consumerSecret", "userAccessToken",
]
_OTHER_KEYS = [
    "tokenId", "maxTokens", "tokenCount", "nextToken", "pageToken", "paidToken", "token",
    "secret", "secretName", "accessTokenUrl",
]


@pytest.mark.parametrize("key", _CREDENTIAL_KEYS)
def test_the_value_under_a_credential_key_is_masked_in_json(key: str) -> None:
    line = json.dumps({key: _SHAPED, "next": 1})
    nested = json.dumps({"arguments": line})

    for text in (line, nested):
        masked = secrets.redact_secrets_in_text(text)
        assert _SHAPED not in masked
        json.loads(masked)
        assert secrets.redact_secrets_in_text(masked) == masked
    assert secrets.redact_json_strings({key: _SHAPED}) == {
        key: "[REDACTED:credential-field]"
    }


@pytest.mark.parametrize("key", _CREDENTIAL_KEYS)
def test_a_line_and_its_structure_are_masked_alike(key: str) -> None:
    """A digest over the structure has to agree with the stored line."""
    value = {key: _SHAPED}

    in_text = json.loads(secrets.redact_secrets_in_text(json.dumps(value)))

    assert secrets.redact_json_strings(value) == in_text


@pytest.mark.parametrize("key", _OTHER_KEYS)
def test_the_value_under_another_key_is_kept(key: str) -> None:
    line = json.dumps({key: _SHAPED})

    assert secrets.redact_secrets_in_text(line) == line
    assert secrets.redact_json_strings({key: _SHAPED}) == {key: _SHAPED}


def test_a_variable_reference_under_a_credential_key_is_kept() -> None:
    value = {"accessToken": "${ACCESS_TOKEN_1}"}

    assert secrets.redact_secrets_in_text(json.dumps(value)) == json.dumps(value)
    assert secrets.redact_json_strings(value) == value


def test_an_older_pack_is_repeated_without_the_new_rules() -> None:
    value = {"accessToken": _SHAPED, "h": "Bearer ab'" + _SHAPED}

    assert secrets.redact_json_strings(value, pack="0.15.5") == value


# ── a ``Bearer`` token split by an apostrophe ──


@pytest.mark.parametrize(
    "written",
    [
        "Authorization: Bearer ab'{v}",
        "Authorization: Bearer ab''{v}",
        "Bearer ab'{v}",
        "Bearer ab''{v}",
        "curl -H 'Authorization: Bearer ab''{v}' u",
        "Bearer abcdefgh12345678'{v}",
    ],
)
def test_nothing_of_a_split_bearer_token_stays(written: str) -> None:
    text = written.format(v=_SHAPED)

    masked = secrets.redact_secrets_in_text(text)

    assert _SHAPED not in masked and "[REDACTED:" in masked
    assert secrets.redact_secrets_in_text(masked) == masked
    stored = secrets.redact_secrets_in_text(json.dumps({"h": text}))
    assert _SHAPED not in json.loads(stored)["h"]


def test_a_name_after_bearer_keeps_its_name() -> None:
    text = "Bearer oauth2_password='" + _SHAPED + "'"

    assert secrets.redact_secrets_in_text(text) == (
        "Bearer oauth2_password='[REDACTED:named-secret-value]'"
    )


# ── an ``sk-`` key split by an apostrophe ──

_SK = "sk" + "-"


@pytest.mark.parametrize(
    "written",
    [
        "{sk}ab'{v}",
        "{sk}'{v}",
        "{sk}proj-ab'{v}",
        "{sk}ant-api03-ab'{v}",
        "{sk}ab''{v}",
        "{sk}ab'\\''{v}",
        "{sk}ab'\"'\"'{v}",
        "{sk}ab'cd'{v}",
        "{sk}abcdefghijklmnopqrstuvwx'{v}",
        "provider rejected {sk}ab'{v} today",
        "x\\n{sk}ab'{v}",
    ],
)
def test_nothing_of_a_split_sk_key_stays(written: str) -> None:
    text = written.format(sk=_SK, v=_SHAPED)

    masked = secrets.redact_secrets_in_text(text)

    assert _SHAPED not in masked and _SK not in masked and "[REDACTED:split-api-key]" in masked
    assert secrets.redact_secrets_in_text(masked) == masked
    stored = secrets.redact_secrets_in_text(json.dumps({"h": text}))
    assert _SHAPED not in json.loads(stored)["h"]


@pytest.mark.parametrize(
    "text",
    [
        "see the sk-learn's guide",
        "sk-learn's `fit` and sk-image's",
        "a key starts with 'sk-' and is long",
        "if value.startswith('sk-'):",
        "prefix = 'sk-' + generated12345",
        "--prefix 'sk-'environment1=prod",
        "the task-'collector12345' step",
        "disk-'x9abc12345' is full",
        "keys = ['sk-', 'abcdefg12345']",
        "sk-ab'x9abc1",
    ],
)
def test_text_that_is_no_split_sk_key_is_unchanged(text: str) -> None:
    assert secrets.redact_secrets_in_text(text) == text


def test_an_older_pack_did_not_have_the_split_sk_key_rule() -> None:
    assert "split-api-key" in secrets.rules_newer_than("0.15.6")
    assert "split-api-key" not in secrets.rules_newer_than("0.15.7")


# ── a flag after a written line break ──


@pytest.mark.parametrize(
    "line",
    [
        "run\\n--token {v}",
        "a\\n--password {v}",
        "x\\n--api-key={v}",
        "x\\r\\n--client-secret {v}",
        "echo\\t--token {v}",
    ],
)
def test_a_flag_after_a_written_line_break_is_masked(line: str) -> None:
    argv = ["sh", "-c", line.format(v=_SHAPED)]

    masked = secrets.mask_secret_flag_values(argv)

    assert _SHAPED not in masked[2] and "[REDACTED:secret-flag-value]" in masked[2]
    assert secrets.mask_secret_flag_values(masked) == masked


@pytest.mark.parametrize(
    "written",
    [
        "foo\\nAuthorization: Bearer {v}",
        "foo\\nX-Api-Key: {v}",
        "foo\\npassword: {v}",
    ],
)
def test_a_header_after_a_written_line_break_is_masked(written: str) -> None:
    assert _SHAPED not in secrets.redact_secrets_in_text(written.format(v=_SHAPED))


@pytest.mark.parametrize(
    "line",
    [
        "p 'x\\n--show-token' abc12345x",
        "a\\n--eos-token abc12345x",
        "x\\n--no-password abc12345x",
        "x\\n--token $TOKEN",
        "x\\n-v abc12345x",
    ],
)
def test_no_other_word_after_a_written_line_break_is_masked(line: str) -> None:
    argv = ["sh", "-c", line]

    assert secrets.mask_secret_flag_values(argv) == argv


# ── what stays as it is, and how long reading takes ──


@pytest.mark.parametrize(
    "text",
    [
        "the bearer of this year's report",
        "Bearer token's lifetime is 3600 seconds",
        "Bearer x_password='short'",
        "if bearer == 'x' + variable12345:",
        "headers = ['Bearer abc', 'application1234']",
        '{"accessToken": null, "clientSecret": "", "idToken": "see the docs"}',
        '{"accessToken": "${ACCESS_TOKEN_1}", "clientSecret": "env:CLIENT_SECRET_2"}',
        "run\\nnext --page-token abc12345x",
        "def get_access_token(client): return client.token",
    ],
)
def test_ordinary_text_and_code_are_unchanged(text: str) -> None:
    assert secrets.redact_secrets_in_text(text) == text


@pytest.mark.parametrize(
    "piece",
    [
        "Bearer a'",
        "Bearer a''''",
        "Authorization: Bearer ab'",
        "sk-",
        "sk-a'",
        "sk-a''''",
        "\\nsk-a",
        'accessToken": "',
        'clientSecret\\": \\"a',
        "\\n--token",
        "x\\n--token ",
    ],
)
def test_a_large_adversarial_text_is_read_in_bounded_time(piece: str) -> None:
    text = (piece * 100_000)[:100_000]
    started = time.perf_counter()

    secrets.redact_secrets_in_text(text)
    secrets.mask_secret_flag_values(["sh", "-c", text])

    assert time.perf_counter() - started < 20
