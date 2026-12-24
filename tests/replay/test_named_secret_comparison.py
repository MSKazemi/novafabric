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
from novafabric.replay._contract import ToolCallMatcher
from novafabric.replay._echo_recovery import recover_tool_results_from_echo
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
#: The pack before `named-secret-value`.
OLD = "0.13.2"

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
}
#: Rules whose match needs more than a value: a URL, a header, a PEM block or its own name.
_NOT_AFTER_A_NAME = {
    "private-key", "bearer-token", "url-access-token", "url-credential", "url-password",
    "url-token-userinfo", "aws-secret-access-key", "named-secret-value",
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


def test_a_value_after_a_name_in_a_list_is_masked_as_in_the_stored_line(tmp_path: Path) -> None:
    value = ["token:", PASSWORD, "token: " + PASSWORD]
    record = _scanned({**_record("x"), "arguments": {"args": value}}, tmp_path)
    assert redact_json_strings({"args": value}) == record["arguments"]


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
    assert rules_newer_than(OLD) == {"named-secret-value"}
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
    assert match.reason == "the tool was recorded, but not with these arguments"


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
    assert ("may also be equal" in reason) is (pack != OLD)


def test_the_recorded_pack_is_read_from_the_proof() -> None:
    proof = {"packs": [{"version": OLD}]}
    assert recorded_pack(proof, [_record("token=x")]) == OLD
    assert recorded_pack_of_text(json.dumps(proof)) == OLD
    # Redacted again by a newer release: its rules were applied.
    again = [_record("token=[REDACTED:named-secret-value]")]
    assert recorded_pack(proof, [], again) is None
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
