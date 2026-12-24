"""The event streams of a run with a content policy hold no content without a key for it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import record
from novafabric.capture._content_policy import (
    LEGACY_CONTENT_POLICY,
    RunContentPolicy,
    resolve_run_content_policy,
)
from novafabric.capture._content_projection import CONTENT_EXT, WITHHELD_TEXT
from novafabric.capture._event_content_projection import apply_event_content_policy
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.capture.event_recorder import EventRecorder, bind_capture, unbind_capture
from novafabric.capture.hooks import install_all, uninstall_all

TEXT = "ZQ-4471"


def _policy(tmp_path: Path, level: str, *, key: bool = True) -> RunContentPolicy:
    if key:
        load_or_create_digest_key(tmp_path / "keys")
    return resolve_run_content_policy(
        preview=True, level=level, key_dir=tmp_path / ("keys" if key else "absent")
    )


def _record_everything(recorder: EventRecorder) -> None:
    recorder.record_network_event(
        "GET", f"https://u:{TEXT}@h.test:8443/v1/files/{TEXT}?q={TEXT}", "h.test"
    )
    recorder.record_file_event("read", "/etc/x", success=False, error=TEXT)
    recorder.record_human_approval("me", "approved", "r", rationale=TEXT)
    record.state_transition(
        0, f"sha256:{TEXT}", f"sha256:{TEXT}", state_before={"a": TEXT}, state_after={"a": TEXT}
    )
    record.memory_operation("write", "key-1", value=TEXT)
    record.guardrail("g", "blocked", details={"matched": TEXT})
    record.evaluator("e", score=0.5, rationale=TEXT)
    record.reranker("rr", documents=[{"document_id": "d1", "rank": 1, "content": TEXT}])
    record.wrap_retriever(
        lambda _query: [{"id": "d2", "content": TEXT, "score": 0.5}], vector_store="v"
    )(TEXT)

    def fails(_query: str) -> list[Any]:
        raise ValueError(TEXT)

    with pytest.raises(ValueError, match=TEXT):
        record.wrap_retriever(fails, vector_store="v")(TEXT)


@pytest.fixture
def run(tmp_path: Path) -> Iterator[Any]:
    handles: list[str] = []

    def start(policy: RunContentPolicy) -> dict[str, list[dict[str, Any]]]:
        writer = CapsuleWriter(f"r{len(handles)}", tmp_path / "runs", content_policy=policy)
        writer.open()
        recorder = EventRecorder(writer.capsule_dir, "r", "r")
        handles.append(bind_capture(recorder, writer))
        _record_everything(recorder)
        assert recorder.drop_counts == {}
        return {
            path.name: [json.loads(line) for line in path.read_text().splitlines()]
            for path in writer.capsule_dir.glob("*.jsonl") if path.read_text()
        }

    yield start
    for handle in handles:
        unbind_capture(handle)


@pytest.mark.parametrize(
    ("level", "key"),
    [("standard", True), ("standard", False), ("air_gapped", True), ("forensic", False)],
)
def test_no_event_holds_content(
    run: Any, tmp_path: Path, level: str, key: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    streams = run(_policy(tmp_path, level, key=key))
    assert len(streams) == 9
    assert TEXT not in json.dumps(streams)

    def only(name: str) -> dict[str, Any]:
        return streams[name][-1]

    # What happened is still there.
    network = only("network_events.jsonl")
    assert (network["host"], network["url"]) == (
        "h.test", f"https://h.test:8443/v1/files/{WITHHELD_TEXT}"
    )
    [document] = only("reranker_events.jsonl")["documents"]
    assert document == {"document_id": "d1", "score": None, "rank": 1}
    assert only("vector_retrievals.jsonl")["error"] == "ValueError"
    assert only("evaluator_events.jsonl")["score"] == 0.5
    block = only("memory_operations.jsonl")["extensions"][CONTENT_EXT]
    assert block["withheld"] == ["value"] and ("value_digest" in block) is key
    assert ("omitted" in block) is not key


def test_a_full_policy_with_a_key_stores_the_event_as_recorded(
    run: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    full = run(_policy(tmp_path, "forensic"))
    legacy = run(LEGACY_CONTENT_POLICY)
    volatile = {"event_id", "timestamp_utc", "duration_ms", "extensions"}
    for name, events in legacy.items():
        assert all("extensions" not in event for event in events)
        assert [{k: v for k, v in e.items() if k not in volatile} for e in full[name]] == [
            {k: v for k, v in e.items() if k not in volatile} for e in events
        ]
    [memory] = full["memory_operations.jsonl"]
    assert "value_digest" in memory["extensions"][CONTENT_EXT]


@pytest.mark.parametrize(("error", "kept"), [
    ("ValueError", "ValueError"), ("ReadTimeout", "ReadTimeout"),
    ("salary", WITHHELD_TEXT), ("ValueError: salary", WITHHELD_TEXT),
])
def test_an_error_is_kept_only_as_an_exception_type(
    tmp_path: Path, error: str, kept: str
) -> None:
    writer = CapsuleWriter("r", tmp_path / "runs", content_policy=_policy(tmp_path, "standard"))
    writer.open()
    recorder = EventRecorder(writer.capsule_dir, "r", "r")
    handle = bind_capture(recorder, writer)
    try:
        recorder.record_file_event("read", "/etc/x", success=False, error=error)
    finally:
        unbind_capture(handle)
    [event] = (writer.capsule_dir / "file_events.jsonl").read_text().splitlines()
    assert json.loads(event)["error"] == kept


@pytest.mark.parametrize(("host", "kept"), [
    ("h.test", "h.test"), ("My_Service", "My_Service"), ("bücher.example", "bücher.example"),
    ("127.0.0.1", "127.0.0.1"), ("::1", "::1"), ("fe80::1%eth0", "fe80::1%eth0"), ("", ""),
    (f"u:{TEXT}@h.test:8443", "h.test"), (f"u:{TEXT}@[::1]:80", "::1"),
    (f"h.test/{TEXT}?q={TEXT}", "h.test"),
    (f"order {TEXT}", WITHHELD_TEXT), (f"fe80::1%a {TEXT}", WITHHELD_TEXT),
    (f"[{TEXT}", WITHHELD_TEXT),
])
def test_a_host_is_only_a_host(tmp_path: Path, host: str, kept: str) -> None:
    event = {"host": host}
    stored = apply_event_content_policy(
        "network_events.jsonl", event, _policy(tmp_path, "standard")
    )
    assert stored["host"] == kept and TEXT not in json.dumps(stored)
    assert ("host_digest" in stored["extensions"][CONTENT_EXT]) is (kept != host)


@pytest.mark.parametrize(("policies", "expected"), [
    (("standard", None), "standard"), ((None, "standard"), "standard"),
    (("forensic", "standard"), "standard"), (("standard", "forensic"), "standard"),
    ((None, "forensic"), "forensic"), (("no key", "standard"), "no key"),
    (("forensic", "no key"), "no key"),
])
def test_a_recorder_bound_twice_follows_the_stricter_policy(
    tmp_path: Path, policies: tuple[str | None, str | None], expected: str
) -> None:
    known = {
        None: LEGACY_CONTENT_POLICY,
        "standard": _policy(tmp_path, "standard"), "forensic": _policy(tmp_path, "forensic"),
        "no key": _policy(tmp_path, "forensic", key=False),
    }
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    recorder = EventRecorder(capsule, "r", "r")
    for number, name in enumerate(policies):
        writer = CapsuleWriter(f"w{number}", tmp_path / "runs", content_policy=known[name])
        unbind_capture(bind_capture(recorder, writer))
    unbind_capture(bind_capture(recorder))  # without a writer nothing changes
    assert recorder.content_policy is known[expected]


def test_the_recorder_the_hooks_make_follows_the_policy_of_their_writer(tmp_path: Path) -> None:
    writer = CapsuleWriter("r", tmp_path / "runs", content_policy=_policy(tmp_path, "standard"))
    writer.open()
    token = install_all(writer=writer, parent_span_id="0" * 16)
    try:
        record.memory_operation("write", "key-1", value=TEXT)
    finally:
        uninstall_all(token)
    [line] = (writer.capsule_dir / "memory_operations.jsonl").read_text().splitlines()
    assert TEXT not in line and "value_digest" in line
