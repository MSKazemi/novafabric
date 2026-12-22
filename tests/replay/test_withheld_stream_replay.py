"""Mocked replay of a capsule whose streamed reply was withheld never reads faithful.

A run's content policy (internal, experimental; no entry point selects it yet)
stores a streamed call without its reply, its chunk cuts or its ``nova.streaming``
block. The capsule here is captured with ``nova capture`` and its model-call
records are then passed through that policy, as a minimized run would have
written them. Replay has nothing to serve or to compare the stream against.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture import _content_projection
from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture._content_projection import CONTENT_EXT, apply_content_policy
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.cli.main import app
from novafabric.replay import _servability
from replay import test_stream_fragments_replay as _streams
from replay.test_stream_fragments_replay import EXT, TEXT, _chat_events, _Server

#: The streamed-replay tests' fake model server and capture environment.
server = _streams.server
env = _streams.env

pytest.importorskip("openai")

runner = CliRunner()
ARGUMENTS = ['{"city":"Paris",', '"days":2}']


def _minimized_capsule(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server, tmp_path: Path
) -> Path:
    monkeypatch.setenv("AGENT_KIND", "chat")
    server.events = _chat_events(ARGUMENTS)
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    key_dir = tmp_path / "keyhome"
    load_or_create_digest_key(key_dir)
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=key_dir)
    stream = capsule / "model-calls.jsonl"
    records = [json.loads(line) for line in stream.read_text().splitlines() if line.strip()]
    assert any(EXT in r.get("extensions", {}) for r in records), "the capture kept the cuts"
    minimized = [apply_content_policy(r, policy)[0] for r in records]
    for record in minimized:
        assert record["extensions"][CONTENT_EXT]["content_stored"] is False
        assert EXT not in record["extensions"] and "nova.streaming" not in record
    stream.write_text("".join(json.dumps(r) + "\n" for r in minimized))
    assert "".join(TEXT) not in stream.read_text()
    return capsule


HELPER = "io.novafabric.sdk_helper"
HELPER_AGENT = """
import os
import anthropic

client = anthropic.Anthropic(
    api_key="sk-ant-test-not-a-key", max_retries=0,
    base_url=os.environ["AGENT_URL"].removesuffix("/v1"),
)
with client.messages.stream(
    model="m", max_tokens=8, messages=[{"role": "user", "content": "q"}]
) as stream:
    for event in stream:
        pass
"""


@pytest.mark.parametrize("marker", ["stored", "only-named-as-withheld", "old-skeleton"])
def test_permissive_replay_of_a_withheld_messages_stream_call_sends_nothing(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server, tmp_path: Path,
    marker: str,
) -> None:
    """``only-named-as-withheld`` is a capsule minimized without the helper marker:
    its content block still names the extension it dropped. ``old-skeleton`` names
    nothing at all; its call may go live and must be counted as live."""
    pytest.importorskip("anthropic")
    from replay.fidelity.test_fidelity_stream_chunks import _messages_events

    env["agent"].write_text(HELPER_AGENT)
    server.events = _messages_events("none")
    result = runner.invoke(
        app, ["capture", "--output-dir", str(env["runs"]), sys.executable, str(env["agent"])]
    )
    assert result.exit_code == 0, result.output
    (capsule,) = [p for p in env["runs"].iterdir() if (p / "capsule.yaml").exists()]
    stream = capsule / "model-calls.jsonl"
    records = [json.loads(line) for line in stream.read_text().splitlines() if line.strip()]
    assert [r["extensions"][HELPER] for r in records] == ["messages.stream"]
    key_dir = tmp_path / "keyhome"
    load_or_create_digest_key(key_dir)
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=key_dir)
    minimized = [apply_content_policy(r, policy)[0] for r in records]
    if marker == "only-named-as-withheld":
        for record in minimized:
            record["extensions"].pop(HELPER, None)
            block = record["extensions"][CONTENT_EXT]
            block["withheld"] = sorted({*block["withheld"], f"extensions.{HELPER}"})
    if marker == "old-skeleton":
        # A projection-failed record written before the skeleton kept the marker:
        # it names no helper and lists no dropped field.
        minimized = [_content_projection._skeleton(r, policy) for r in records]
        for record in minimized:
            record["extensions"].pop(HELPER, None)
    stream.write_text("".join(json.dumps(r) + "\n" for r in minimized))

    dry = runner.invoke(
        app,
        ["replay", str(capsule), "-o", str(tmp_path / "dry"), "--dry-run", "--permissive"],
    )
    replay = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--permissive"]
    )

    live = _result(env)["replay_contract"]["model_calls_live"]
    if marker == "old-skeleton":
        # Nothing in the record says which helper made the call, so replay passes it
        # through: --permissive may call live, but the report must say so.
        assert live == server.hits - 1, f"a live call went unreported: {replay.output}"
        assert live == 1
        assert "[intercepted, not served (no network)]" not in dry.output
        return
    assert server.hits == 1, f"the replay sent a request: {replay.output}"
    assert live == 0
    assert "[intercepted, not served (no network)] model call (anthropic, " in dry.output


@pytest.mark.parametrize("projection", ["works", "fails"])
def test_a_minimized_record_keeps_the_stream_helper_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, projection: str
) -> None:
    if projection == "fails":
        def broken(*args: Any) -> Any:
            raise RuntimeError("no")

        monkeypatch.setattr(_content_projection, "_minimized", broken)
    load_or_create_digest_key(tmp_path)
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=tmp_path)
    record = _sdk_record("anthropic.messages")
    record["extensions"][HELPER] = "messages.stream"
    minimized = apply_content_policy(record, policy)[0]
    assert minimized["extensions"][HELPER] == "messages.stream"
    assert minimized["extensions"][CONTENT_EXT]["content_stored"] is False


def _result(env: dict[str, Path]) -> dict[str, Any]:
    (replay_dir,) = list(env["replays"].iterdir())
    result: dict[str, Any] = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    return result


def test_strict_replay_refuses_a_withheld_streamed_call(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server, tmp_path: Path
) -> None:
    capsule = _minimized_capsule(env, monkeypatch, server, tmp_path)
    result = runner.invoke(
        app, ["replay", str(capsule), "-o", str(env["replays"]), "--require-faithful"]
    )
    assert result.exit_code != 0, result.output
    doc = _result(env)
    assert doc["status"] == "aborted"
    assert doc["error"]["type"] == "ModelSurfaceNotServable"
    assert doc["model_calls_not_servable"] == 1
    assert (doc.get("fidelity") or {}).get("verdict") != "faithful"
    assert server.hits == 1, "only the capture reached the server"
    for text in (doc["error"]["message"], " ".join(result.output.split())):
        assert "its content was withheld (the capsule does not store it)" in text
        assert "nothing ran live" in text


def test_dry_run_says_the_withheld_call_is_intercepted_not_live(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server, tmp_path: Path
) -> None:
    capsule = _minimized_capsule(env, monkeypatch, server, tmp_path)
    line = "[intercepted, not served (no network)] model call (openai, "
    for flags, exit_code in (([], 1), (["--permissive"], 0)):
        result = runner.invoke(
            app, ["replay", str(capsule), "-o", str(env["replays"]), "--dry-run", *flags]
        )
        assert result.exit_code == exit_code, result.output
        assert line in result.output
        assert "[LIVE] model call" not in result.output
        assert "its content was withheld" in result.output
    assert server.hits == 1, "only the capture reached the server"


def test_permissive_replay_of_a_withheld_streamed_call_is_not_faithful(
    env: dict[str, Path], monkeypatch: pytest.MonkeyPatch, server: _Server, tmp_path: Path
) -> None:
    """The call is intercepted, nothing is served for it, nothing runs live and the
    divergence says the content was withheld. The workload gets an empty stream and
    exits 1."""
    capsule = _minimized_capsule(env, monkeypatch, server, tmp_path)
    result = runner.invoke(
        app,
        [
            "replay",
            str(capsule),
            "-o",
            str(env["replays"]),
            "--permissive",
            "--require-faithful",
        ],
    )
    assert result.exit_code != 0, result.output
    doc = _result(env)
    assert doc["model_calls_not_servable"] == 1
    fidelity = doc["fidelity"]
    assert fidelity["verdict"] != "faithful", fidelity
    checks = {c["name"]: c for c in fidelity["checks"]}
    assert checks["live_calls"]["equal"] is False
    assert checks["divergence"]["equal"] is False
    assert "stream_bytes" not in checks, "no stream was served from the capsule"
    divergences = {d["kind"]: d["message"] for d in doc["replay_contract"]["divergences"]}
    assert set(divergences) >= {"model_surface_not_servable", "model_queue_exhausted"}
    assert doc["status"] == "failure" and doc["exit_code"] == 1, doc
    assert doc["replay_contract"]["model_calls_live"] == 0
    assert server.hits == 1, "the replay served nothing from the live server"
    message = divergences["model_surface_not_servable"]
    assert "not served from the capsule" in message
    assert "its content was withheld" in message
    assert "no model call was counted live in this replay" in message
    assert "ran live" not in message
    assert "its content was withheld" in " ".join(result.output.split())


def _record(*, choices: list[Any], block: bool) -> dict[str, Any]:
    record: dict[str, Any] = {
        "gen_ai.system": "openai",
        "status": "success",
        "gen_ai.request.messages": [],
        "gen_ai.response.choices": choices,
    }
    if block:
        record["extensions"] = {CONTENT_EXT: {"content_stored": False}}
    return record


def test_only_a_record_that_holds_no_content_counts_as_withheld() -> None:
    records = [
        _record(choices=[], block=True),
        _record(choices=[], block=False),  # never recorded, not withheld
        _record(choices=[{"message": {"content": "x"}}], block=True),  # content is there
        "not a record",
    ]
    assert _servability.count_content_withheld(records) == 1


@pytest.mark.parametrize(
    ("withheld", "total", "expected"),
    [
        (0, 1, ""),
        (1, 1, "its content was withheld (the capsule does not store it); "),
        (2, 2, "their content was withheld (the capsule does not store it); "),
        (1, 3, "the content of 1 of them was withheld (the capsule does not store it); "),
    ],
)
def test_the_withheld_text_says_how_many_calls(
    withheld: int, total: int, expected: str
) -> None:
    assert _servability.describe_content_withheld(withheld, total) == expected


def _sdk_record(
    surface: str = "openai.chat.completions", *, withheld: bool = False
) -> dict[str, Any]:
    record = _record(choices=[], block=withheld)
    record["gen_ai.response.id"] = "resp-1"
    record.setdefault("extensions", {})["io.novafabric.api_surface"] = surface
    return record


def _without_id(record: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in record.items() if k != "gen_ai.response.id"}


@pytest.mark.parametrize(
    ("record", "intercepted"),
    [
        (_sdk_record(), True),
        (_sdk_record(withheld=True), True),
        (_sdk_record("openai.responses"), True),
        (_sdk_record("anthropic.messages"), True),
        # No parsed response: a with_raw_response call looks like this, and runs live.
        (_without_id(_sdk_record()), False),
        # A minimized record no longer says whether messages.stream() made the call.
        (_sdk_record("anthropic.messages", withheld=True), False),
        (_sdk_record("anthropic.messages.with_raw_response"), False),
        (_sdk_record("generic-wire"), False),
        (_sdk_record("ollama.chat"), False),
        (_record(choices=[], block=False), False),
        ("not a record", False),
    ],
)
def test_only_a_call_replay_surely_answers_is_called_intercepted(
    record: Any, intercepted: bool
) -> None:
    assert _servability.is_intercepted_unserved(record, [record]) is intercepted


def test_a_capsule_with_a_served_stream_helper_intercepts_a_minimized_anthropic_call() -> None:
    record = _sdk_record("anthropic.messages", withheld=True)
    helper = _sdk_record("anthropic.messages")
    helper["extensions"]["io.novafabric.sdk_helper"] = "messages.stream"
    assert _servability.is_intercepted_unserved(record, [helper, record]) is True


def test_a_capsule_captured_before_async_calls_were_recorded_stays_live() -> None:
    """Replay passes async and streamed calls through for such a capsule."""
    unmarked = _record(choices=[{"message": {"content": "x"}}], block=False)
    record = _sdk_record()
    assert _servability.is_intercepted_unserved(record, [unmarked, record]) is False
