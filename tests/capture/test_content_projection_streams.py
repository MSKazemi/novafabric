"""A run's content policy on a streamed OpenAI Chat call (internal, experimental).

A streamed record carries how the reply was delivered: where each chunk was cut
(``io.novafabric.stream_fragments``: the length of every content and argument
string) and the ``nova.streaming`` block. Those lengths come from the content, so
a run that withholds content drops them, and they are not part of any commitment:
two runs that received the same reply cut differently do not diff as changed. A
run that keeps content records them as before.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture._content_projection import CONTENT_EXT, apply_content_policy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.capture.hooks import install_all, uninstall_all
from novafabric.capture.hooks._stream_fragments import STREAM_FRAGMENTS_EXT
from novafabric.capture.record_roles import RECORD_ROLE_EXT
from novafabric.diff import DiffEngine
from novafabric.replay._servability import NOT_SERVABLE, SERVABLE, classify

httpx = pytest.importorskip("httpx")
openai = pytest.importorskip("openai")

SPAN = "0" * 16
REPLY = "canary-streamed-reply-K9QW4"
ARGUMENTS = json.dumps({"q": "canary-streamed-argument-T6ZP1"})


def _sse(pieces: list[str], arguments: list[str]) -> bytes:
    def chunk(delta: dict[str, Any], finish: str | None = None) -> str:
        body = {
            "id": "chatcmpl-stream",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "gpt-4o",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return f"data: {json.dumps(body)}\n\n"

    events = [chunk({"role": "assistant", "content": ""})]
    events += [chunk({"content": piece}) for piece in pieces]
    for i, part in enumerate(arguments):
        call: dict[str, Any] = {"index": 0, "function": {"arguments": part}}
        if i == 0:
            call.update(id="call_1", type="function")
            call["function"]["name"] = "lookup"
        events.append(chunk({"tool_calls": [call]}))
    events.append(chunk({}, "tool_calls" if arguments else "stop"))
    return ("".join(events) + "data: [DONE]\n\n").encode()


def _cut(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


@pytest.fixture(autouse=True)
def _clean_hooks() -> Iterator[None]:
    uninstall_all()
    yield
    uninstall_all()


@pytest.fixture
def key_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "keyhome"
    load_or_create_digest_key(directory)
    return directory


def _run(
    tmp_path: Path,
    name: str,
    level: str | None,
    key_dir: Path,
    size: int,
    reply: str = REPLY,
    stop: str | None = None,
) -> Path:
    policy = (
        None
        if level is None
        else resolve_run_content_policy(preview=True, level=level, key_dir=key_dir)
    )
    body = _sse(_cut(reply, size), _cut(ARGUMENTS, size))

    def server(request: Any) -> Any:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    writer = CapsuleWriter(f"run-{name}", tmp_path / name, content_policy=policy)
    writer.open()
    token = install_all(writer, SPAN)
    try:
        client = openai.OpenAI(
            api_key="sk-test",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(server)),
        )
        stream = client.chat.completions.create(
            model="gpt-4o",
            messages=[{"role": "user", "content": "q"}],
            stream=True,
            **({} if stop is None else {"stop": [stop]}),
        )
        text = "".join(c.choices[0].delta.content or "" for c in stream if c.choices)
        assert text == reply, "the workload got the whole reply"
    finally:
        uninstall_all(token)
    return writer.capsule_dir


def _logical(capsule: Path) -> dict[str, Any]:
    lines = (capsule / "model-calls.jsonl").read_text().splitlines()
    (record,) = [r for r in map(json.loads, lines) if r["extensions"][RECORD_ROLE_EXT] == "logical"]
    return record


def test_a_run_that_keeps_content_records_the_cuts(tmp_path: Path, key_dir: Path) -> None:
    for level in (None, "forensic"):
        record = _logical(_run(tmp_path, f"keep-{level}", level, key_dir, size=5))
        fragments = record["extensions"][STREAM_FRAGMENTS_EXT]["fragments"]
        # The role chunk delivers an empty content string first: a fragment of length 0.
        assert [n for _, tool, n in fragments if tool is None] == [
            0,
            *(len(p) for p in _cut(REPLY, 5)),
        ]
        assert isinstance(record["nova.streaming"], dict)


def test_a_minimized_run_drops_the_cuts(tmp_path: Path, key_dir: Path) -> None:
    record = _logical(_run(tmp_path, "min", "standard", key_dir, size=5))
    assert STREAM_FRAGMENTS_EXT not in record["extensions"]
    assert "nova.streaming" not in record
    withheld = record["extensions"][CONTENT_EXT]["withheld"]
    assert f"extensions.{STREAM_FRAGMENTS_EXT}" in withheld and "nova.streaming" in withheld
    assert REPLY not in json.dumps(record)


def test_minimized_runs_cut_differently_do_not_diff_as_changed(
    tmp_path: Path, key_dir: Path
) -> None:
    first = _run(tmp_path, "a", "standard", key_dir, size=3)
    other = _run(tmp_path, "b", "standard", key_dir, size=7)
    assert (
        _logical(first)["extensions"][CONTENT_EXT]["withheld_digest"]
        == (_logical(other)["extensions"][CONTENT_EXT]["withheld_digest"])
    )
    (pair,) = DiffEngine().compare(first, other).model_call_pairs
    assert pair["changed"] is False and pair["content_changed"] is False
    assert "content_not_comparable" not in pair


def test_minimized_runs_with_another_reply_still_diff_as_changed(
    tmp_path: Path, key_dir: Path
) -> None:
    first = _run(tmp_path, "a", "standard", key_dir, size=3)
    other = _run(tmp_path, "b", "standard", key_dir, size=3, reply=REPLY[::-1])
    # The streamed reply is committed per choice; withheld_digest covers the other
    # withheld fields, which are equal here.
    block_a, block_b = (_logical(c)["extensions"][CONTENT_EXT] for c in (first, other))
    assert block_a["choices"][0]["digest"] != block_b["choices"][0]["digest"]
    assert block_a["withheld_digest"] == block_b["withheld_digest"]
    (pair,) = DiffEngine().compare(first, other).model_call_pairs
    assert pair["changed"] is True and pair["content_changed"] is True


def test_minimized_streamed_runs_with_other_withheld_content_get_another_digest(
    tmp_path: Path, key_dir: Path
) -> None:
    """Content outside the reply (here a stop sequence) is in withheld_digest."""
    first = _run(tmp_path, "a", "standard", key_dir, size=3, stop="canary-stop-one")
    other = _run(tmp_path, "b", "standard", key_dir, size=7, stop="canary-stop-two")
    block_a, block_b = (_logical(c)["extensions"][CONTENT_EXT] for c in (first, other))
    assert block_a["choices"][0]["digest"] == block_b["choices"][0]["digest"]
    assert block_a["withheld_digest"] != block_b["withheld_digest"]
    (pair,) = DiffEngine().compare(first, other).model_call_pairs
    assert pair["changed"] is True and pair["content_changed"] is True


def test_a_record_carrying_the_cuts_is_minimized_without_them(key_dir: Path) -> None:
    policy = resolve_run_content_policy(preview=True, level="standard", key_dir=key_dir)
    record = {
        "model_call_id": "01M8Z7DN91GXQWBEYJTPBEJ794",
        "status": "success",
        "gen_ai.request.messages": [{"role": "user", "content": "q"}],
        "gen_ai.response.choices": [{"index": 0, "message": {"content": REPLY}}],
        "nova.streaming": {"streamed": True, "chunk_count": 9, "first_token_ms": 12},
        "extensions": {
            STREAM_FRAGMENTS_EXT: {
                "fragments": [[0, None, 3], [0, None, 24]],
                "argument_styles": [],
            }
        },
    }
    out, omitted = apply_content_policy(record, policy)
    assert omitted is None
    assert STREAM_FRAGMENTS_EXT not in out["extensions"] and "nova.streaming" not in out
    timed = json.loads(json.dumps(record))
    timed["nova.streaming"]["first_token_ms"] = 99
    timed["extensions"][STREAM_FRAGMENTS_EXT]["fragments"] = [[0, None, 27]]
    again, _ = apply_content_policy(timed, policy)
    assert again["extensions"][CONTENT_EXT] == out["extensions"][CONTENT_EXT]


def test_a_minimized_streamed_call_is_never_served_by_mocked_replay(
    tmp_path: Path, key_dir: Path
) -> None:
    kept = _logical(_run(tmp_path, "keep", None, key_dir, size=5))
    minimized = _logical(_run(tmp_path, "min", "standard", key_dir, size=5))
    assert classify([kept]) == [SERVABLE]
    assert classify([minimized]) == [NOT_SERVABLE]
