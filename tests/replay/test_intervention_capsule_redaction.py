"""The capsule an intervention replay writes gets the capture secret scan."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture import _tool_codec as codec
from novafabric.capture.hooks._python_tool import PAYLOADS_OFF_REASON
from novafabric.cli.main import app
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags

# Built at run time, so no file in this repository holds a token-shaped string.
_TOKEN = "gh" + "p_" + "a1B2c3D4e5F6" * 3
_NAMED_KEY = "aws_secret_access_key"
_NAMED = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
_STREAMS = ("model-calls.jsonl", "tool-calls.jsonl")

_SUBSTITUTIONS = {
    "model-response": ("model-calls", {"replace_model_response": f"use {_TOKEN}"}),
    "tool-result": ("tool-calls", {"replace_tool_result": {_NAMED_KEY: _NAMED, "t": _TOKEN}}),
    "payload": ("tool-calls", {"mutate_payload": {"arguments": {_NAMED_KEY: _NAMED}}}),
    "arguments-in-a-string": (
        "model-calls",
        {
            "replace_model_response": {
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "f", "arguments": json.dumps({_NAMED_KEY: _NAMED})},
                    }
                ]
            }
        },
    ),
    "request": (
        "model-calls",
        {"mutate_payload": {"gen_ai.request.messages": [{"role": "user", "content": _TOKEN}]}},
    ),
}


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "run-int"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.dump({"run_id": "run-int"}))
    (capsule / "model-calls.jsonl").write_text(json.dumps({
        "model_call_id": "m1",
        "gen_ai.request.messages": [{"role": "user", "content": "hello"}],
        "gen_ai.response.choices": [
            {"index": 0, "message": {"role": "assistant", "content": "hi"}}
        ],
    }) + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps(
        {"tool_call_id": "t1", "tool_name": "db", "arguments": {}, "result": {"rows": 3}}
    ) + "\n")
    return capsule


def _intervene(
    tmp_path: Path, stream: str, substitution: dict[str, Any]
) -> tuple[Any, Path, Path]:
    capsule = _capsule(tmp_path)
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.dump({"target": {"stream": stream, "event_index": 0}, **substitution}))
    base = tmp_path / "replays"
    flags = ReplayFlags(mode="intervention", intervention_file=spec)
    result = ReplayEngine(capsule_dir=capsule, flags=flags, base_dir=base).run()
    return result, base / result.replay_id, capsule


@pytest.mark.parametrize("name", list(_SUBSTITUTIONS))
def test_no_file_of_the_intervention_result_holds_the_secret(
    tmp_path: Path, name: str
) -> None:
    _result, result_dir, _capsule_dir = _intervene(tmp_path, *_SUBSTITUTIONS[name])

    for path in result_dir.rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert _TOKEN not in text and _NAMED not in text, path.name
    assert any("[REDACTED:" in (result_dir / n).read_text() for n in _STREAMS)


def test_the_proof_records_what_was_redacted(tmp_path: Path) -> None:
    _result, result_dir, _ = _intervene(tmp_path, *_SUBSTITUTIONS["tool-result"])

    proof = json.loads((result_dir / "redaction-proof.json").read_text())
    assert {f["target_ref"] for f in proof["findings"]} >= {"tool-calls.jsonl"}
    assert {f["rule_id"] for f in proof["findings"]} >= {
        "github-token", "aws-secret-access-key",
    }
    manifest = yaml.safe_load((result_dir / "capsule.yaml").read_text())
    assert manifest["redaction_proof_ref"] == "redaction-proof.json"
    shown = CliRunner().invoke(app, ["scan-secrets", str(result_dir)])
    assert shown.exit_code == 0, shown.output
    assert "github-token" in shown.output


def test_a_substitution_without_a_secret_is_written_as_given(tmp_path: Path) -> None:
    _result, result_dir, source = _intervene(
        tmp_path, "tool-calls", {"replace_tool_result": {"rows": 0}}
    )

    (tool,) = [json.loads(x) for x in (result_dir / "tool-calls.jsonl").read_text().splitlines()]
    assert tool["result"] == {"rows": 0}
    assert (result_dir / "model-calls.jsonl").read_text() == (
        source / "model-calls.jsonl"
    ).read_text()
    proof = json.loads((result_dir / "redaction-proof.json").read_text())
    assert proof["findings"] == []


def test_a_failed_scan_leaves_no_unscanned_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture.secrets import SecretScannerV0

    def boom(self: Any) -> dict[str, Any]:
        raise OSError("disk")

    monkeypatch.setattr(SecretScannerV0, "scan_and_redact", boom)

    result, result_dir, _ = _intervene(tmp_path, *_SUBSTITUTIONS["model-response"])

    assert result.status == "success"
    left = sorted(p.name for p in result_dir.rglob("*") if p.is_file())
    assert left == ["replay_result.yaml"]


def test_a_secret_in_a_check_reaches_neither_the_manifest_nor_the_result(tmp_path: Path) -> None:
    check = {
        "name": f"sees {_TOKEN}", "event_index": 0, "field": "result.t",
        "contains": _TOKEN, "fatal": True,
    }
    for fatal in (False, True):
        result, result_dir, _ = _intervene(
            tmp_path / str(fatal), "tool-calls",
            {"replace_tool_result": {"t": "other" if fatal else _TOKEN},
             "checks": [{**check, "fatal": fatal}]},
        )
        assert result.status == ("aborted" if fatal else "success")
        for path in result_dir.rglob("*"):
            if path.is_file():
                assert _TOKEN not in path.read_text(), path.name
        if not fatal:
            manifest = (result_dir / "capsule.yaml").read_text()
            assert "[REDACTED:github-token]" in manifest


def test_the_result_says_the_capsule_was_removed_and_the_log_carries_no_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.capture.secrets import SecretScannerV0

    def boom(self: Any) -> dict[str, Any]:
        raise ValueError(f"cannot parse line: {_TOKEN}")

    monkeypatch.setattr(SecretScannerV0, "scan_and_redact", boom)

    _result, result_dir, _ = _intervene(tmp_path, *_SUBSTITUTIONS["model-response"])

    written = yaml.safe_load((result_dir / "replay_result.yaml").read_text())
    assert written["intervention"]["output_capsule_removed"] == (
        "the secret scan of the intervention capsule did not complete"
    )
    assert "capsule removed" in caplog.text
    assert _TOKEN not in caplog.text
    assert _TOKEN not in (result_dir / "replay_result.yaml").read_text()


def test_the_capsule_is_finalized_like_every_other_and_its_result_not_rewritten(
    tmp_path: Path,
) -> None:
    result, result_dir, _ = _intervene(tmp_path, *_SUBSTITUTIONS["model-response"])

    manifest = yaml.safe_load((result_dir / "capsule.yaml").read_text())
    assert manifest["evidence_digests"]
    written = yaml.safe_load((result_dir / "replay_result.yaml").read_text())
    assert written["replay_capsule_ref"] == result.replay_capsule_ref == "capsule.yaml"
    assert written["capsule_seal"] == result.capsule_seal
    assert "replay_result.yaml" in json.dumps(manifest["evidence_digests"])



# What capture keeps below `forensic`: no payload on a digest-only tool record, and no
# inline media bytes. The intervention capsule keeps no more than that.

_PRIVATE = "planted private text " + _TOKEN
_PRIVATE_PART = "planted private text"


def _digest_only_capsule(tmp_path: Path) -> Path:
    capsule = _capsule(tmp_path)
    (capsule / "tool-calls.jsonl").write_text(json.dumps({
        "tool_call_id": "t1",
        "tool_name": "db",
        "transport": "python",
        "arguments": {},
        "result": None,
        "status": "success",
        "extensions": {
            codec.TOOL_SURFACE_EXT: codec.TOOL_SURFACE_PYTHON_FUNCTION,
            codec.RESULT_CODEC_EXT: codec.CODEC_NOT_SERVABLE,
            codec.NOT_SERVABLE_REASON_EXT: PAYLOADS_OFF_REASON,
            codec.ARGUMENTS_DIGEST_EXT: "recorded-arguments",
            codec.RESULT_DIGEST_EXT: "recorded-result",
        },
    }) + "\n")
    return capsule


def _run(tmp_path: Path, capsule: Path, spec_body: dict[str, Any]) -> tuple[Any, Path]:
    spec = tmp_path / "spec.yaml"
    spec.write_text(yaml.dump(spec_body))
    base = tmp_path / "replays"
    flags = ReplayFlags(mode="intervention", intervention_file=spec)
    result = ReplayEngine(capsule_dir=capsule, flags=flags, base_dir=base).run()
    return result, base / result.replay_id


def _files_text(result_dir: Path) -> str:
    return "".join(p.read_text() for p in sorted(result_dir.rglob("*")) if p.is_file())


@pytest.mark.parametrize(
    "substitution",
    [
        {"replace_tool_result": {"note": _PRIVATE}},
        {"mutate_payload": {"arguments": {"q": _PRIVATE}, "result": _PRIVATE}},
        {"mutate_payload": {"status": "error", "error": {"type": "E", "message": _PRIVATE}}},
    ],
    ids=["result", "arguments-and-result", "error-message"],
)
def test_a_digest_only_tool_record_stays_digest_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, substitution: dict[str, Any]
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    check = {"name": "ran", "stream": "tool-calls", "event_index": 0,
             "field": "intervened", "equals": True}

    result, result_dir = _run(tmp_path, _digest_only_capsule(tmp_path), {
        "target": {"stream": "tool-calls", "event_index": 0},
        "checks": [check], **substitution,
    })

    assert result.status == "success"
    assert result.intervention["checks"][0]["passed"] is True
    text = _files_text(result_dir)
    assert _PRIVATE_PART not in text and _TOKEN not in text
    (tool,) = [json.loads(x) for x in (result_dir / "tool-calls.jsonl").read_text().splitlines()]
    ext = tool["extensions"]
    if "replace_tool_result" in substitution:
        assert tool["result"] is None
        assert ext[codec.RESULT_DIGEST_EXT].startswith("sha256:")
    elif "arguments" in substitution["mutate_payload"]:
        assert tool["arguments"] == {} and tool["result"] is None
        assert ext[codec.ARGUMENTS_DIGEST_EXT] != "recorded-arguments"
    else:
        assert tool["error"] == {"type": "E", "message": "(not recorded at this capture level)"}


def test_a_check_on_a_withheld_substitution_is_decided_on_the_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")

    result, result_dir = _run(tmp_path, _digest_only_capsule(tmp_path), {
        "target": {"stream": "tool-calls", "event_index": 0},
        "replace_tool_result": {"note": "planted private text"},
        "checks": [{"name": "note", "stream": "tool-calls", "event_index": 0,
                    "field": "result.note", "contains": "private", "fatal": True}],
    })

    assert result.status == "success"
    assert result.intervention["checks"][0]["passed"] is True
    assert _PRIVATE_PART not in _files_text(result_dir)


def test_at_forensic_a_digest_only_record_keeps_the_substitution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")

    _result, result_dir = _run(tmp_path, _digest_only_capsule(tmp_path), {
        "target": {"stream": "tool-calls", "event_index": 0},
        "replace_tool_result": {"note": "planted private text"},
    })

    (tool,) = [json.loads(x) for x in (result_dir / "tool-calls.jsonl").read_text().splitlines()]
    assert tool["result"] == {"note": "planted private text"}


@pytest.mark.parametrize("stored", [False, True], ids=["default", "media-opt-in"])
def test_inline_media_in_a_substitution_is_kept_as_capture_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    if stored:
        monkeypatch.setenv("NOVAFABRIC_CAPTURE_MEDIA", "1")
    raw = b"planted-media-bytes" * 4
    data = base64.b64encode(raw).decode()
    part = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}

    _result, result_dir = _run(tmp_path, _capsule(tmp_path), {
        "target": {"stream": "model-calls", "event_index": 0},
        "mutate_payload": {"gen_ai.request.messages": [{"role": "user", "content": [part]}]},
    })

    assert data not in (result_dir / "model-calls.jsonl").read_text()
    media = [p.read_bytes() for p in (result_dir / "outputs").rglob("*") if p.is_file()]
    assert media == ([raw] if stored else [])
