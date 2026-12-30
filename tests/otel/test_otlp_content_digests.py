# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""OTLP ingest keyed content digests.

Acceptance criteria:

- Every withheld field carries ``{"alg": "hmac-sha256", "key_id", "digest"}``: an
  HMAC-SHA-256 under the installation key, domain-separated by field name, that a
  stdlib recomputation reproduces. It is not a plain SHA-256 of the text.
- Same content and same key give the same digest; another installation
  (``NOVAFABRIC_HOME``) gives another ``key_id`` and another digest.
- With content stored (``forensic``) the same fields carry the same digests under
  ``otlp.content_digests``.
- The digest survives the finalize scan and the residual pass byte for byte, in
  both modes; at the default level no marker reaches any capsule byte.
- A key that cannot be read or created never fails ingest: content is still
  withheld, ``digest`` is ``null`` with a fixed reason, and no unkeyed hash is
  written.
- ``nova diff`` never reports two capsules whose digests come from different
  installations as unchanged: the pair is "not comparable", the verdict says so
  and ``--assert-no-regressions`` exits 2.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.content_digest import (
    DigestKeyUnavailableError,
    clear_digest_key_cache,
)
from novafabric.otel import content_gate
from novafabric.otel.content_gate import (
    DIGESTS_RECORD_KEY,
    WITHHELD_RECORD_KEY,
    canonical_content,
    field_domain,
)
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp_content_defaults"

#: Marker that matches no credential rule (see test_otlp_content_defaults.py).
C1 = "sk-test-0000000000000000SYNTHETIC"
C2 = "sk-" + "SYNTHETIC" + "0" * 26
C2_PLACEHOLDER = "@@C2@@"

KEY_A = bytes([1]) * 32
KEY_B = bytes([2]) * 32

_TAG = b"novafabric.content-digest.v1\x00"


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    clear_digest_key_cache()


def _payload() -> dict[str, Any]:
    text = (FIXTURES / "traces-content.json").read_text(encoding="utf-8")
    payload: dict[str, Any] = json.loads(text.replace(C2_PLACEHOLDER, C2))
    return payload


def _chat(text: str) -> dict[str, Any]:
    """One chat span whose input message is *text*, and one tool span."""
    messages = json.dumps([{"role": "user", "parts": [{"type": "text", "content": text}]}])
    return {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "name": "chat m",
                                "startTimeUnixNano": "1000000000",
                                "endTimeUnixNano": "2000000000",
                                "attributes": {
                                    "gen_ai.operation.name": "chat",
                                    "gen_ai.request.model": "m",
                                    "gen_ai.input.messages": messages,
                                },
                            },
                            {
                                "name": "execute_tool t",
                                "startTimeUnixNano": "2000000000",
                                "endTimeUnixNano": "3000000000",
                                "attributes": {
                                    "gen_ai.tool.name": "t",
                                    "gen_ai.tool.call.result": f"result {text}",
                                },
                            },
                        ]
                    }
                ]
            }
        ]
    }


def _answered_chat(text: str) -> dict[str, Any]:
    """:func:`_chat` whose source also reports the provider and the reply: a diff does
    not call a field equal that neither side reported (ADR-0428)."""
    payload = _chat(text)
    reply = [{"role": "assistant", "parts": [{"type": "text", "content": "ok"}]}]
    payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"].update(
        {"gen_ai.provider.name": "openai", "gen_ai.output.messages": json.dumps(reply)}
    )
    return payload


def _expected(key: bytes, name: str, value: Any) -> str:
    """Independent stdlib recomputation of a digest."""
    data = _TAG + f"otlp.{name}".encode() + b"\x00" + canonical_content(value).encode()
    return hmac.new(key, data, hashlib.sha256).hexdigest().upper()


def _records(capsule: Path, name: str) -> list[dict[str, Any]]:
    lines = (capsule / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line]


def _capsule_bytes(capsule: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(capsule.rglob("*")) if p.is_file())


def _manifest(capsule: Path) -> dict[str, Any]:
    manifest: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    return manifest


def _digests(record: dict[str, Any]) -> dict[str, Any]:
    """Field -> digest block of a record, whichever mode wrote it."""
    if WITHHELD_RECORD_KEY in record:
        return {k: v["digest"] for k, v in record[WITHHELD_RECORD_KEY].items()}
    digests: dict[str, Any] = record.get(DIGESTS_RECORD_KEY, {})
    return digests


# ── the digest ──────────────────────────────────────────────────────────────


def test_a_digest_is_a_keyed_hmac_a_stdlib_recomputation_reproduces() -> None:
    result = ingest_otlp_json(_chat("hello"), digest_key=KEY_A)
    (chat,) = result.model_calls
    value = _chat("hello")["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"][
        "gen_ai.input.messages"
    ]
    block = chat[WITHHELD_RECORD_KEY]["gen_ai.input.messages"]["digest"]
    assert block == {
        "alg": "hmac-sha256",
        "key_id": hashlib.sha256(KEY_A).hexdigest()[:16],
        "digest": _expected(KEY_A, "gen_ai.input.messages", value),
    }
    assert result.content_key_id == block["key_id"]
    assert result.content_digest_unavailable is None


def test_the_digest_differs_from_a_plain_sha256_of_the_same_text() -> None:
    (tool,) = ingest_otlp_json(_chat("hello"), digest_key=KEY_A).tool_calls
    digest = tool[WITHHELD_RECORD_KEY]["gen_ai.tool.call.result"]["digest"]["digest"]
    plain = hashlib.sha256(b"result hello").hexdigest()
    assert digest.lower() != plain
    assert plain not in json.dumps(tool).lower()


def test_same_content_and_same_key_give_the_same_digest() -> None:
    one = ingest_otlp_json(_chat("hello"), digest_key=KEY_A).model_calls[0]
    two = ingest_otlp_json(_chat("hello"), digest_key=KEY_A).model_calls[0]
    assert _digests(one) == _digests(two)
    other = ingest_otlp_json(_chat("goodbye"), digest_key=KEY_A).model_calls[0]
    assert _digests(one) != _digests(other)


def test_the_installation_key_is_stable_across_ingests() -> None:
    first = ingest_otlp_json(_payload())
    clear_digest_key_cache()
    second = ingest_otlp_json(_payload())
    assert first.content_key_id == second.content_key_id
    assert _digests(first.model_calls[0]) == _digests(second.model_calls[0])


def test_two_installations_give_different_key_ids_and_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "install-1"))
    one = ingest_otlp_json(_payload())
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "install-2"))
    two = ingest_otlp_json(_payload())
    assert one.content_key_id != two.content_key_id
    digests_one, digests_two = _digests(one.model_calls[0]), _digests(two.model_calls[0])
    assert digests_one.keys() == digests_two.keys()
    for name in digests_one:
        assert digests_one[name]["digest"] != digests_two[name]["digest"], name


def test_equal_text_in_two_fields_gives_two_digests() -> None:
    assert field_domain("gen_ai.input.messages") != field_domain("gen_ai.output.messages")
    gate = content_gate.ContentDigester.from_key(KEY_A)
    assert (
        gate.block("gen_ai.prompt", "x")["digest"] != gate.block("gen_ai.completion", "x")["digest"]
    )


def test_an_unusual_field_name_still_has_a_valid_domain() -> None:
    for name in ("gen_ai.has space", "gen_ai.café", "gen_ai." + "x" * 300, "gen_ai.tab\t"):
        domain = field_domain(name)
        assert domain.startswith("otlp.key-sha256.")
        assert domain.isascii() and " " not in domain
    gate = content_gate.ContentDigester.from_key(KEY_A)
    assert len(gate.block("gen_ai.has space", "x")["digest"]) == 64


def test_the_canonical_form_ignores_key_order() -> None:
    gate = content_gate.ContentDigester.from_key(KEY_A)
    assert gate.block("f", {"a": 1, "b": [2]}) == gate.block("f", {"b": [2], "a": 1})


def test_a_wrong_length_explicit_key_is_refused() -> None:
    with pytest.raises(ValueError):
        ingest_otlp_json(_chat("hello"), digest_key=b"short")


def test_the_key_never_appears_in_a_repr() -> None:
    gate = content_gate.ContentDigester.from_key(KEY_A)
    assert repr(KEY_A) not in repr(gate)


# ── full mode keeps digests too ─────────────────────────────────────────────


def test_full_mode_records_the_same_digests_beside_the_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    default = ingest_otlp_json(_payload(), digest_key=KEY_A)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    full = ingest_otlp_json(_payload(), digest_key=KEY_A)
    assert full.content_mode == "full"
    for stored, withheld in zip(
        full.model_calls + full.tool_calls, default.model_calls + default.tool_calls, strict=True
    ):
        assert WITHHELD_RECORD_KEY not in stored
        assert stored[DIGESTS_RECORD_KEY] == _digests(withheld)


# ── capsules: markers, survival through finalize, manifest ─────────────────


@pytest.mark.parametrize("level", [None, "forensic"])
def test_digests_survive_the_finalize_scan_and_the_residual_pass(
    level: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """write_ingest_capsule runs the real finalize: main scan, residual pass, digests."""
    if level is not None:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    result = ingest_otlp_json(_payload())
    capsule = write_ingest_capsule(result, tmp_path / "runs")

    for name, records in (
        ("model-calls.jsonl", result.model_calls),
        ("tool-calls.jsonl", result.tool_calls),
    ):
        written = _records(capsule, name)
        assert len(written) == len(records)
        for before, after in zip(records, written, strict=True):
            expected = _digests(before)
            assert expected, name
            assert _digests(after) == expected, name
        text = (capsule / name).read_text(encoding="utf-8")
        assert "[REDACTED:together-api-key" not in text, name
    proof = json.loads((capsule / "redaction-proof.json").read_text())
    assert "together-api-key" not in json.dumps(proof.get("findings", []))


def test_default_level_capsule_holds_no_marker_and_names_the_key(tmp_path: Path) -> None:
    raw = (FIXTURES / "traces-content.json").read_text(encoding="utf-8")
    assert C1 in raw and C2_PLACEHOLDER in raw  # the absence checks are not vacuous
    result = ingest_otlp_json(_payload())
    capsule = write_ingest_capsule(result, tmp_path / "runs")
    stored = _capsule_bytes(capsule)
    assert C1.encode() not in stored
    assert C2.encode() not in stored
    metadata = _manifest(capsule)["metadata"]
    assert metadata["otlp.content"] == "digest"
    assert metadata["otlp.content_key_id"] == result.content_key_id
    assert "otlp.content_digest_unavailable" not in metadata


# ── a key that cannot be used ───────────────────────────────────────────────


def test_an_unusable_home_still_ingests_and_withholds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_a_dir = tmp_path / "a-file"
    not_a_dir.write_text("x")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(not_a_dir / "home"))

    result = ingest_otlp_json(_payload())

    assert result.content_mode == "digest"
    assert result.content_key_id is None
    assert result.content_digest_unavailable == "content-digest key cannot be read or created"
    chat = result.model_calls[0]
    assert "gen_ai.input.messages" not in chat
    for name, block in _digests(chat).items():
        assert block["digest"] is None, name
        assert block["key_id"] is None, name
        assert block["reason"] == result.content_digest_unavailable, name
    assert C1 not in json.dumps(result.model_calls + result.tool_calls)
    assert str(tmp_path) not in json.dumps(result.model_calls + result.tool_calls)


def _refuse_key(*_args: Any, **_kwargs: Any) -> bytes:
    raise DigestKeyUnavailableError("the content-digest key /secret/path cannot be read")


def test_a_refused_key_writes_a_capsule_with_null_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(content_gate, "cached_digest_key", _refuse_key)
    result = ingest_otlp_json(_payload())
    capsule = write_ingest_capsule(result, tmp_path / "runs")

    stored = _capsule_bytes(capsule)
    assert C1.encode() not in stored
    assert b"/secret/path" not in stored  # the reason is fixed text, never the error
    metadata = _manifest(capsule)["metadata"]
    assert metadata["otlp.content"] == "digest"
    assert "otlp.content_key_id" not in metadata
    assert metadata["otlp.content_digest_unavailable"] == result.content_digest_unavailable
    for record in _records(capsule, "model-calls.jsonl"):
        assert all(block["digest"] is None for block in _digests(record).values())


def test_no_unkeyed_hash_replaces_a_missing_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(content_gate, "cached_digest_key", _refuse_key)
    (tool,) = ingest_otlp_json(_chat("hello")).tool_calls
    dumped = json.dumps(tool).lower()
    assert hashlib.sha256(b"result hello").hexdigest() not in dumped
    assert tool[WITHHELD_RECORD_KEY]["gen_ai.tool.call.result"]["digest"]["digest"] is None


def test_a_refused_key_still_answers_200_on_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    monkeypatch.setattr(content_gate, "cached_digest_key", _refuse_key)
    base = tmp_path / "runs"
    base.mkdir()
    token = "test-token-1234567890abcdef"
    client = TestClient(create_app(token=token, capsule_dir=base, db_path=tmp_path / "registry.db"))
    resp = client.post(
        "/api/otlp/v1/traces",
        json=_payload(),
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == "digest"
    assert C1 not in resp.text
    assert C1.encode() not in _capsule_bytes(base / resp.json()["capsule_id"])


# ── nova diff never reads digests from two installations as "same" ─────────


def _capsule_in_home(home: Path, base: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    return write_ingest_capsule(ingest_otlp_json(_payload()), base)


def test_diff_of_two_installations_is_not_comparable_not_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.diff._engine import NOT_COMPARABLE_OTHER_KEY, DiffEngine
    from novafabric.diff._format import format_github_annotations, format_text

    a = _capsule_in_home(tmp_path / "install-1", tmp_path / "runs-1", monkeypatch)
    b = _capsule_in_home(tmp_path / "install-2", tmp_path / "runs-2", monkeypatch)
    report = DiffEngine().compare(a, b)

    pairs = report.model_call_pairs + report.tool_call_pairs
    assert pairs and all(p["content_not_comparable"] == NOT_COMPARABLE_OTHER_KEY for p in pairs)
    assert report.content_not_comparable_count == len(pairs)
    assert report.as_dict()["content_not_comparable"] == len(pairs)
    for output in (format_text(report), format_github_annotations(report)):
        lowered = output.lower()
        assert "identical" not in lowered
        assert "same content" not in lowered
        assert "No differences found." not in [
            line.split("::")[-1].strip() for line in output.splitlines()
        ]
        assert "not comparable" in lowered


def test_diff_cli_gate_exits_2_across_installations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli.main import app

    a = _capsule_in_home(tmp_path / "install-1", tmp_path / "runs-1", monkeypatch)
    b = _capsule_in_home(tmp_path / "install-2", tmp_path / "runs-2", monkeypatch)
    runner = CliRunner()

    text = runner.invoke(app, ["diff", str(a), str(b)])
    assert text.exit_code == 0, text.output
    out = " ".join(text.output.split())  # undo terminal wrapping
    assert "identical" not in out.lower()
    assert "not comparable" in out
    assert "No differences found." not in out

    gated = runner.invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])
    assert gated.exit_code == 2, gated.output
    assert isinstance(gated.exception, SystemExit)

    doc = json.loads(runner.invoke(app, ["diff", str(a), str(b), "--output-format", "json"]).stdout)
    assert doc["content_not_comparable"] > 0
    assert doc["has_changes"] is False


def test_diff_under_one_key_compares_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.diff._engine import DiffEngine
    from novafabric.diff._format import format_text

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "install"))
    same_a = write_ingest_capsule(ingest_otlp_json(_answered_chat("hello")), tmp_path / "a")
    same_b = write_ingest_capsule(ingest_otlp_json(_answered_chat("hello")), tmp_path / "b")
    changed = write_ingest_capsule(ingest_otlp_json(_answered_chat("goodbye")), tmp_path / "c")

    same = DiffEngine().compare(same_a, same_b)
    assert not same.has_changes
    assert same.content_not_comparable_count == 0
    assert all(p["content_changed"] is False for p in same.model_call_pairs)
    assert "No differences found." in format_text(same).splitlines()

    different = DiffEngine().compare(same_a, changed)
    assert different.has_changes
    (pair,) = different.model_call_pairs
    assert pair["content_changed"] is True and pair["changed"] is True
    assert different.first_divergence is not None
    assert "content" in different.first_divergence["aspects"]


def test_diff_of_a_null_digest_is_not_comparable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.diff._engine import NOT_COMPARABLE_UNAVAILABLE, DiffEngine

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "install"))
    keyed = write_ingest_capsule(ingest_otlp_json(_chat("hello")), tmp_path / "a")
    monkeypatch.setattr(content_gate, "cached_digest_key", _refuse_key)
    unkeyed = write_ingest_capsule(ingest_otlp_json(_chat("hello")), tmp_path / "b")

    report = DiffEngine().compare(keyed, unkeyed)
    assert not report.has_changes
    assert {p["content_not_comparable"] for p in report.model_call_pairs} == {
        NOT_COMPARABLE_UNAVAILABLE
    }
