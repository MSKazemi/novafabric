"""Replay compares masked values with the rules the capsule was recorded with.

A capsule holds a line the scanner masked; replay masks the same value in a structure, or
holds only a digest of it. Both must agree on which rule names a value, and a rule that is
newer than the capsule must not be applied to one side only.

Fake keys are built from two pieces: push protection scans the public mirror's bytes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import _tool_codec as codec
from novafabric.capture.hooks._python_tool import PAYLOADS_OFF_REASON
from novafabric.capture.secrets import (
    _RULE_SINCE,
    _RULES,
    PACK_VERSION,
    SecretScannerV0,
    pack_can_be_repeated,
    redact_json_strings,
    redact_secrets_in_text,
    rules_newer_than,
)
from novafabric.replay._contract import ToolCallMatcher, normalized_arg_hash
from novafabric.replay._echo_recovery import recover_tool_results_from_echo
from novafabric.replay._fidelity import StreamDigest, _stream_check
from novafabric.replay._recorded_pack import (
    RECORDED_PACK_EXT,
    mark_recorded_pack,
    recorded_pack,
    recorded_pack_of_text,
)
from novafabric.replay._request_compare import compare_request

_BODY = "Ab3dEf6hIj" * 3 + "Kl3mNp"
_HEX = "0123456789abcdef"
PASSWORD = "hunter2" + "Correct!"
OTHER = "Zq7Rt9" + "Lm2Nb4"
#: A pack before `named-secret-value`. No release had it.
OLD = "0.13.2"
#: The pack of the last release before `named-secret-value`.
RELEASED = "0.9.0"

#: One value of each shape a rule knows, as it can stand after a name.
KNOWN = {
    "novafabric-api-key": "nvfk" + "_ab12cd34_" + _BODY + "Qr5sTu8v",
    "novafabric-webhook-secret": "nvwh" + "_ab12cd34_" + _BODY + "Qr5sTu8v",
    "anthropic-api-key": "sk-ant" + "-api03-" + _BODY * 2 + "Qr5sTu8vWx1yZa2bCd3eF",
    "openai-api-key": "sk-" + "proj-" + _BODY * 2,
    "huggingface-token": "hf" + "_" + _BODY[:34],
    "replicate-api-key": "r8" + "_" + (_BODY + "Qr5sTu8vWx1yZa2b")[:37],
    "groq-api-key": "gsk" + "_" + _BODY + "Qr5sTu8vWx1yZa2b",
    "perplexity-api-key": "pplx" + "-" + _BODY + "Qr5sTu8vWx1yZa2b",
    "together-prefixed-key": "tgp" + "_v1_" + _BODY + "Qr5sTu8v",
    "langfuse-key": "sk-lf" + "-3f2504e0-4f89-11d3-9a0c-0305e82c3301",
    "langsmith-key": "ls" + "__" + _BODY + "Qr5sTu8vWx1y",
    "weaviate-api-key": "wcs" + "_" + _BODY,
    "qdrant-api-key": "qdrant" + "_" + _BODY,
    "pinecone-api-key": "pcsk" + "_" + _BODY,
    "aws-access-key-id": "AKIA" + "IOSFODNN7EXAMPLE",
    "github-token": "ghp" + "_" + _BODY,
    "github-fine-grained-pat": "github" + "_pat_" + _BODY,
    "jwt": "eyJ" + _BODY + ".eyJ" + _BODY + "." + _BODY,
    "slack-token": "xoxb" + "-123456789012-" + _BODY,
    "google-api-key": "AIza" + (_BODY + "Qr5sTu8v")[:35],
    "gitlab-token": "glpat" + "-" + _BODY[:20],
    "stripe-live-key": "sk" + "_live_" + _BODY[:24],
    "cohere-api-key": (_BODY + "Qr5sTu8v")[:40],
    "together-api-key": _HEX * 4,
    "mistral-api-key": (_BODY + "Qr5sTu8v")[:32],
    "langsmith-api-key": "lsv2" + "_pt_" + _BODY,
    "github-app-installation-token": "ghs" + "_123456_eyJ" + _BODY + "." + _BODY + "." + _BODY,
    "npm-token": "npm" + "_" + (_BODY + "Qr5sTu8v")[:36],
    "pypi-token": "pypi-" + "AgE" + _BODY * 2,
    "databricks-token": "da" + "pi" + _HEX * 2,
    "sendgrid-api-key": "SG" + "." + _BODY[:22] + "." + (_BODY * 2)[:43],
    "google-oauth-client-secret": "GOC" + "SPX-" + _BODY[:28],
    "google-oauth-access-token": "ya29" + "." + _BODY * 2,
    "vault-token": "hvs" + "." + _BODY,
    "age-secret-key": "AGE-SECRET-" + "KEY-1" + "QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L" * 2,
    "xai-api-key": "xai" + "-" + _BODY * 2,
    "openai-userless-key": "sk-" + "None-" + _BODY,
}
#: Rules whose match needs more than a value: a URL, a header, a PEM block or its own name.
_NOT_AFTER_A_NAME = {
    "private-key", "bearer-token", "url-access-token", "url-credential", "url-password",
    "url-token-userinfo", "aws-secret-access-key", "named-secret-value",
    "encoded-url-credential", "encoded-url-password", "password-field",
    "credential-field", "api-key-field", "split-bearer-token", "split-api-key",
    "basic-auth-header", "cookie-header", "telegram-bot-token", "webhook-url-secret",
    "curl-user-password", "mysql-password", "pgpass-line", "env-secret-value", "docker-auth",
    "npmrc-auth", "curl-cookie", "cookie-jar", "sshpass-password",
}


def _scanned(record: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    """*record* as a finished capsule holds it."""
    path = tmp_path / "model-calls.jsonl"
    path.write_text(json.dumps(record) + "\n")
    SecretScannerV0(capsule_dir=tmp_path, run_id="01TEST").scan_and_redact()
    out: dict[str, Any] = json.loads(path.read_text())
    return out


def _record(text: str) -> dict[str, Any]:
    return {
        "gen_ai.request.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": text}],
        "tool_name": "sh", "arguments": {"cmd": text},
    }


def _sent(text: str) -> dict[str, Any]:
    return {"model": "m", "messages": [{"role": "user", "content": text}]}


def test_every_rule_is_covered_or_said_not_to_be() -> None:
    assert {str(r["id"]) for r in _RULES} == set(KNOWN) | _NOT_AFTER_A_NAME


@pytest.mark.parametrize("name", ["API_TOKEN=", "api_key: ", 'client_secret="'])
@pytest.mark.parametrize("rule", sorted(KNOWN))
def test_a_known_key_after_a_name_compares_equal(rule: str, name: str, tmp_path: Path) -> None:
    """The rule that knows the value names it, in the stored line and on the replayed side."""
    text = f"run with {name}{KNOWN[rule]}" + ('"' if name.endswith('"') else "")
    record = _scanned(_record(text), tmp_path)

    assert f"[REDACTED:{rule}]" in record["arguments"]["cmd"]
    assert redact_json_strings({"cmd": text}) == record["arguments"]
    assert compare_request(record, _sent(text)) == []
    assert ToolCallMatcher([record]).match(None, "sh", {"cmd": text}).record is record
    assert codec.redacted_arguments_digest({"cmd": text}) == codec.redacted_arguments_digest(
        record["arguments"]
    )
    assert codec.echo_digest(text) == codec.echo_digest(record["arguments"]["cmd"])


#: Where a URL holds a value: a parameter or the password, plain or percent-encoded.
IN_A_URL = [
    "/cb?token={}&a=1", "/cb?access_token={}&a=1", "/go?next=%2Fcb%3Ftoken%3D{}%26a%3D1&p=2",
    "/go?next=%252Fcb%253Ftoken%253D{}", "https://u:{}@h/x", "/go?next=https%3A%2F%2Fu%3A{}%40h%2Fx",
]


@pytest.mark.parametrize("url", IN_A_URL)
@pytest.mark.parametrize("rule", sorted(KNOWN))
def test_a_known_key_in_a_url_compares_equal(rule: str, url: str, tmp_path: Path) -> None:
    text = url.format(KNOWN[rule])
    record = _scanned(_record(text), tmp_path)

    assert KNOWN[rule] not in record["arguments"]["cmd"]
    assert redact_json_strings({"cmd": text}) == record["arguments"]
    assert compare_request(record, _sent(text)) == []
    assert ToolCallMatcher([record]).match(None, "sh", {"cmd": text}).record is record


def test_a_value_that_goes_on_after_a_known_key_is_hidden_whole() -> None:
    """Only a name changes: what the URL rule hid in a structure stays hidden."""
    for url in ("/cb?token={}&a=1", "/go?next=%2Fcb%3Ftoken%3D{}%26a%3D1"):
        out = redact_json_strings({"cmd": url.format(KNOWN["github-token"] + "/" + PASSWORD)})
        assert PASSWORD not in out["cmd"]


@pytest.mark.parametrize("pack", [RELEASED, OLD, "0.14.0", "0.14.1", "0.15.0"])
def test_an_older_pack_keeps_the_name_its_digests_were_taken_with(pack: str) -> None:
    """Pack 0.15.0 is the first that names the known key and not the URL parameter."""
    url = "/cb?access_token={}&a=1"
    for given in (pack, None):
        out = redact_json_strings({"cmd": url.format(KNOWN["github-token"])}, pack=given)
        name = "github-token" if given in (None, "0.15.0") else "url-access-token"
        assert out == {"cmd": url.format(f"[REDACTED:{name}]")}


def test_two_keys_written_together_compare_equal(tmp_path: Path) -> None:
    """The first mask uncovers the second key, which only the next pass then masks."""
    text = "key " + KNOWN["together-api-key"] + KNOWN["aws-access-key-id"] + " end"
    assert compare_request(_scanned(_record(text), tmp_path), _sent(text)) == []


def test_a_colour_code_elsewhere_in_the_line_changes_nothing(tmp_path: Path) -> None:
    text = "password=-" + KNOWN["mistral-api-key"]
    plain = _scanned(_record(text), tmp_path)["arguments"]
    arguments = {"cmd": text, "out": "\x1b[1mok\x1b[0m " + KNOWN["github-token"]}
    record = _scanned({**_record("x"), "arguments": arguments}, tmp_path)
    assert record["arguments"]["cmd"] == plain["cmd"]
    assert record["arguments"] == redact_json_strings(arguments)
    assert ToolCallMatcher([record]).match(None, "sh", arguments).record is record


@pytest.mark.parametrize(
    "value",
    [
        ["token:", PASSWORD, "token: " + PASSWORD],
        ["API_TOKEN:", KNOWN["github-token"]],
        "token=" + KNOWN["github-token"] + ".",
        "clone with GITHUB_TOKEN=" + KNOWN["github-token"] + "@git.example/org/repo",
        "password=" + KNOWN["mistral-api-key"] + "!" + PASSWORD,
        "password=" + KNOWN["groq-api-key"] + "\x1b[0mAPI_TOKEN=\"" + PASSWORD + '"',
    ],
)
def test_a_value_after_a_name_is_compared_as_in_the_stored_line(
    value: object, tmp_path: Path
) -> None:
    """The structure can hide more than the stored line does; both sides then hide it."""
    arguments = {"args": value}
    record = _scanned({**_record("x"), "arguments": arguments}, tmp_path)
    assert redact_json_strings(arguments) == redact_json_strings(record["arguments"])
    assert ToolCallMatcher([record]).match(None, "sh", arguments).record is record


@pytest.mark.parametrize("depth", [1, 2, 3, 4, 5])
def test_a_quoted_value_in_nested_json_is_masked_alike(depth: int) -> None:
    """Each level doubles the backslashes, and the line has one level more than the string."""
    text = f'password="{PASSWORD}"'
    for _ in range(depth):
        text = json.dumps({"a": text})
    line = redact_secrets_in_text(text)
    assert PASSWORD not in line
    assert json.loads(line) == redact_json_strings(json.loads(text))


# -- a capsule recorded before a rule -------------------------------------------


def _old(records: list[Any]) -> list[Any]:
    return mark_recorded_pack(records, OLD)


def test_the_rules_of_an_older_pack() -> None:
    assert set(_RULE_SINCE) <= {str(r["id"]) for r in _RULES}
    assert rules_newer_than(PACK_VERSION) == frozenset()
    encoded = {"encoded-url-credential", "encoded-url-password"}
    latest = {
        "langsmith-api-key", "github-app-installation-token", "npm-token", "pypi-token",
        "databricks-token", "sendgrid-api-key", "google-oauth-client-secret",
        "google-oauth-access-token", "vault-token", "age-secret-key", "xai-api-key",
        "openai-userless-key", "basic-auth-header", "cookie-header", "telegram-bot-token",
        "webhook-url-secret", "curl-user-password", "mysql-password", "pgpass-line",
        "env-secret-value", "docker-auth", "npmrc-auth", "curl-cookie", "cookie-jar",
        "sshpass-password",
    }
    newest = {"credential-field", "split-bearer-token", "split-api-key", "api-key-field"} | latest
    assert rules_newer_than("0.15.10") == latest
    assert rules_newer_than("0.15.7") == {"api-key-field"} | latest
    assert rules_newer_than("0.15.6") == {"split-api-key", "api-key-field"} | latest
    assert rules_newer_than("0.15.5") == newest
    assert rules_newer_than("0.14.1") == encoded | {"password-field"} | newest
    assert rules_newer_than(OLD) == {"named-secret-value", "password-field"} | encoded | newest
    assert "github-token" in rules_newer_than("0.6.0")
    for unknown in (None, "", "latest", "0.13", 13, "0.13.2-rc1", "9" * 5000 + ".0.0"):
        assert rules_newer_than(unknown) == frozenset()
        assert pack_can_be_repeated(unknown)
    assert redact_json_strings("token=" + PASSWORD, pack=OLD) == "token=" + PASSWORD
    assert redact_json_strings(["AccessKey=", "a" + KNOWN["jwt"]], pack=OLD) == (
        redact_json_strings(["AccessKey=", "a" + KNOWN["jwt"]])
    )


def test_a_changed_value_is_seen_in_an_older_capsule() -> None:
    (record,) = _old([_record("secret=web-tls-1")])
    assert compare_request(record, _sent("secret=web-tls-1")) == []
    assert compare_request(record, _sent("secret=web-tls-2")) == ["messages"]
    match = ToolCallMatcher([record]).match(None, "sh", {"cmd": "secret=web-tls-2"})
    assert match.record is None
    assert "could not be compared" not in str(match.reason)


@pytest.mark.parametrize("pack", [RELEASED, "0.12.0", OLD])
def test_an_equal_digest_is_not_called_other_arguments(pack: str) -> None:
    """Pack 0.14.0 reads `auth=` in a URL: an older one took the digest over the clear value."""
    arguments = {"url": "https://api.example/v1?auth=" + PASSWORD}
    record = _digest_only({}, pack)
    record["extensions"][codec.ARGUMENTS_DIGEST_EXT] = normalized_arg_hash(arguments)
    match = ToolCallMatcher(mark_recorded_pack([record], pack)).match(None, "sh", arguments)
    if pack == RELEASED:  # it had no `url-credential`, so its rules are repeated here
        assert match.record is not None
    else:
        assert match.record is None
        assert "could not be compared" in str(match.reason) and pack in str(match.reason)


@pytest.mark.parametrize(
    ("older", "text"),
    [
        ("0.14.0", "/x?u=a%2F" + KNOWN["aws-access-key-id"]),
        ("0.15.0", r"/x?u=a\0" + KNOWN["aws-access-key-id"]),
        ("0.15.1", ":password => '" + PASSWORD + "'"),
        ("0.15.2", "Bearer " + "0123456789abcdef" + ":" + PASSWORD),
        ("0.15.3", "password_" + "0123456789abcdef" + "-" + PASSWORD),
        ("0.15.4", "password=Abc1" + "\u00e9" * 5),
        ("0.15.8", "-----BEGIN " + "PRIVATE KEY-----\n" + _HEX * 4 + "\npassword: " + PASSWORD),
        ("0.15.9", "password:" + " " * 8 + PASSWORD),
    ],
)
def test_a_digest_taken_before_a_rule_read_more_is_not_called_other_arguments(
    older: str, text: str
) -> None:
    """Packs 0.14.1, 0.15.1 to 0.15.5, 0.15.9 and 0.15.10 have no new rule, but read a secret
    in more places: the pack before kept it in the digest."""
    arguments = {"url": text}
    record = _digest_only({}, older)
    record["extensions"][codec.ARGUMENTS_DIGEST_EXT] = normalized_arg_hash(arguments)
    pack = recorded_pack({"packs": [{"version": older}]})
    assert pack == older
    match = ToolCallMatcher(mark_recorded_pack([record], pack)).match(None, "sh", arguments)
    assert match.record is None
    assert "could not be compared" in str(match.reason) and older in str(match.reason)
    other = ToolCallMatcher(mark_recorded_pack([record], pack)).match(None, "sh", {"cmd": "ls"})
    assert other.reason == "the tool was recorded, but not with these arguments"


def test_an_encoded_credential_in_an_older_capsule_is_compared_in_full() -> None:
    """The rules pack 0.15.0 added are left out for a capsule of 0.14.1."""
    arguments = {"url": "/go?next=%2Fcb%3Ftoken%3D" + PASSWORD}
    record = _digest_only(arguments, "0.14.1")
    assert record["extensions"][codec.ARGUMENTS_DIGEST_EXT] == normalized_arg_hash(arguments)
    pack = recorded_pack({"packs": [{"version": "0.14.1"}]})
    assert pack == "0.14.1"
    matcher = ToolCallMatcher(mark_recorded_pack([record], pack))
    assert matcher.match(None, "sh", {"url": arguments["url"] + "x"}).record is None
    assert matcher.match(None, "sh", arguments).record is not None
    now = _digest_only(arguments, PACK_VERSION)
    assert now["extensions"][codec.ARGUMENTS_DIGEST_EXT] != normalized_arg_hash(arguments)


def test_masked_output_of_a_pack_that_read_less_is_not_called_different() -> None:
    """The ids of the rules can be equal in two packs that read differently (0.15.1, 0.15.2)."""
    def equal(recorded: str, one: str, other: str) -> bool | None:
        proofs = [
            {"packs": [{"version": version, "rules_hash": "sha256:a"}]}
            for version in (recorded, PACK_VERSION)
        ]
        digests = [StreamDigest(digest, redacted=True) for digest in (one, other)]
        return _stream_check("stdout_sha256", *digests, *proofs).equal

    for older in ("0.14.0", "0.15.0", "0.15.1", "0.15.2", "0.15.4", "0.15.8", "0.15.9"):
        assert equal(older, "x", "y") is None
        assert equal(older, "x", "x") is True
    assert equal(PACK_VERSION, "x", "y") is False


def _digest_only(arguments: dict[str, Any], pack: str) -> dict[str, Any]:
    digest = codec.redacted_arguments_digest(arguments, pack=pack)
    return {
        "tool_name": "sh", "arguments": {}, "tool_call_id": "t1", "transport": "python",
        "extensions": {
            "io.novafabric.tool_surface": "python.function",
            codec.ARGUMENTS_DIGEST_EXT: digest,
            codec.NOT_SERVABLE_REASON_EXT: PAYLOADS_OFF_REASON,
            codec.RESULT_CODEC_EXT: codec.CODEC_NOT_SERVABLE,
        },
    }


def test_a_digest_of_an_older_capsule_still_matches() -> None:
    arguments = {"cmd": "psql host=db password=" + PASSWORD}
    records = _old([_digest_only(arguments, OLD)])
    matcher = ToolCallMatcher(records)
    changed = matcher.match(None, "sh", {"cmd": "psql host=db password=" + OTHER})
    assert changed.record is None
    assert matcher.match(None, "sh", arguments).record is records[0]


def test_a_pack_that_cannot_be_repeated_is_not_called_other_arguments() -> None:
    """`url-password` read less in 0.12.0: the digest may differ for an equal value."""
    login = {"cmd": "redis-cli -u redis://u:" + "p/9x" + "Kq7@cache.example"}
    record = _digest_only({"cmd": "x"}, "0.12.0")
    matcher = ToolCallMatcher(mark_recorded_pack([record], "0.12.0"))
    match = matcher.match(None, "sh", login)
    assert match.record is None
    assert "could not be compared" in str(match.reason) and "0.12.0" in str(match.reason)
    plain = matcher.match(None, "sh", {"cmd": "ls"})
    assert plain.reason == "the tool was recorded, but not with these arguments"


@pytest.mark.parametrize("pack", [OLD, "0.12.0"])
def test_a_result_of_an_older_capsule_is_recovered(pack: str) -> None:
    value = "login ok token=" + PASSWORD
    record = _digest_only({}, pack)
    record["status"] = "success"
    record["result"] = None
    record["extensions"].update({
        "io.novafabric.tool_surface": "langchain.tool",
        "io.novafabric.langchain_tool_call_id": "call_A",
        codec.RESULT_DIGEST_EXT: codec.encode_result(value, keep_value=False, pack=pack).digest,
    })
    models = [{
        "model_call_id": "m1",
        "gen_ai.request.messages": [{"role": "tool", "tool_call_id": "call_A", "content": value}],
    }]
    (out,) = recover_tool_results_from_echo([record], models, pack=pack)
    assert out["result"] == {"value": value}

    models[0]["gen_ai.request.messages"][0]["content"] = "something else"  # type: ignore[index]
    (kept,) = recover_tool_results_from_echo([record], models, pack=pack)
    reason = kept["extensions"][codec.NOT_SERVABLE_REASON_EXT]
    assert "may also be equal" in reason


def test_the_recorded_pack_is_read_from_the_proof() -> None:
    proof = {"packs": [{"version": OLD}]}
    assert recorded_pack(proof) == OLD
    assert recorded_pack_of_text(json.dumps(proof)) == OLD
    # Redacted again by a newer release: its rules were applied to the records.
    finding = {"rule_id": "named-secret-value", "target_ref": "tool-calls.jsonl"}
    assert recorded_pack({**proof, "findings": [finding]}) is None
    for other in (
        {**finding, "rule_id": "github-token"}, {**finding, "target_ref": "outputs/stdout.txt"},
        {}, 3, {"rule_id": ["x"], "target_ref": {}},
    ):
        assert recorded_pack({**proof, "findings": [other]}) == OLD
    assert recorded_pack({**proof, "findings": 3}) == OLD
    for other in (None, {}, {"packs": []}, {"packs": [3]}, {"packs": [{"version": PACK_VERSION}]}):
        assert recorded_pack(other) is None
    for text in (None, "", "[", "[]", "3"):
        assert recorded_pack_of_text(text) is None


def test_marking_leaves_the_records_of_the_capsule_alone() -> None:
    record = _record("x")
    (copy,) = mark_recorded_pack([record], OLD)
    assert copy["extensions"] == {RECORDED_PACK_EXT: OLD}
    assert "extensions" not in record
    assert mark_recorded_pack([record], None) == [record]
