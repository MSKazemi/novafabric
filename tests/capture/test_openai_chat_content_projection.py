"""A run's content policy on the OpenAI sync Chat path, end to end (internal, experimental).

The real ``openai`` SDK talks to an ``httpx.MockTransport``; every capture hook is
installed by :func:`~novafabric.capture.hooks.install_all` into a real
:class:`~novafabric.capture.capsule.CapsuleWriter` built with an explicit content
policy, which is the only way to select a policy other than the legacy one.

Each call carries distinct synthetic canaries, one per place content travels: the
system and user messages, a credential-shaped value, an inline image, a stop
sequence, the reply, a tool-call argument and an error body. The minimized
checks look for every canary, its base64 form and its plain SHA-256 in every
file under the capsule, in what spool re-emission would send, in every log
record and on stdout/stderr. Positive controls show the same canaries in a
legacy or full capsule, so an absence is not vacuous.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from typer.testing import CliRunner

from novafabric.capture import _content_projection
from novafabric.capture._content_policy import (
    LEGACY_CONTENT_POLICY,
    REASON_KEY_INSECURE,
    REASON_KEY_MALFORMED,
    REASON_KEY_MISSING,
    REASON_KEY_REVOKED,
    ContentRetention,
    RunContentPolicy,
    resolve_run_content_policy,
)
from novafabric.capture._content_projection import (
    CONTENT_EXT,
    REASON_PROJECTION_FAILED,
    WITHHELD_TEXT,
)
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import (
    KEY_FILE_NAME,
    digest_key_id,
    load_digest_key,
    load_or_create_digest_key,
)
from novafabric.capture.event_recorder import get_current_recorder
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.hooks import install_all, uninstall_all
from novafabric.capture.record_roles import LOGICAL_CALL_ID_EXT, RECORD_ROLE_EXT
from novafabric.capture.spool_sink import emit_call_events_from_capsule
from novafabric.cli.main import app
from novafabric.diff import DiffEngine
from novafabric.diff._engine import NOT_COMPARABLE_UNAVAILABLE
from novafabric.replay._servability import is_servable

httpx = pytest.importorskip("httpx")
openai = pytest.importorskip("openai")

SPAN = "0" * 16
REPO = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((REPO / "src" / "novafabric" / "schemas" / "model-call.schema.json").read_text())

SYSTEM = "canary-system-ordinary-M4RT8"
PROMPT = "canary-prompt-ordinary-Q7XK2"
#: Credential-shaped (``openai-api-key`` rule), assembled at runtime so no source holds one.
SECRET = "sk-" + "SYNTHETIC" + "1" * 26
STOP = "canary-stop-sequence-J2FC9"
MEDIA = b"canary-media-bytes-R6TY4"
REPLY = "canary-reply-ordinary-H3VN6"
TOOL_ARGUMENT = "canary-tool-argument-B8DL1"
ERROR_DETAIL = "canary-error-detail-Z5PW3"

CANARIES: dict[str, str] = {
    "system": SYSTEM, "prompt": PROMPT, "secret": SECRET, "stop": STOP,
    "media": MEDIA.decode(), "reply": REPLY, "tool-argument": TOOL_ARGUMENT,
    "error": ERROR_DETAIL,
}
_HEX64 = re.compile(r"^[0-9A-F]{64}$")


def _messages(prompt: str = PROMPT) -> list[dict[str, Any]]:
    image = "data:image/png;base64," + base64.b64encode(MEDIA).decode()
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": [
            {"type": "text", "text": f"{prompt} {SECRET}"},
            {"type": "image_url", "image_url": {"url": image}},
        ]},
    ]


def _completion(model: str, reply: str = REPLY, finish_reason: str = "stop") -> dict[str, Any]:
    if model == "gpt-4o-tools":
        message: dict[str, Any] = {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "lookup", "arguments": json.dumps({"q": TOOL_ARGUMENT})},
        }]}
        finish = "tool_calls"
    else:
        message, finish = {"role": "assistant", "content": reply}, finish_reason
    return {
        "id": "chatcmpl-proj", "object": "chat.completion", "created": 1, "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
    }


@dataclass
class _Server:
    """The model endpoint: counts requests, independently of what capture records."""

    reply: str = REPLY
    error_detail: str = ERROR_DETAIL
    finish_reason: str = "stop"
    requests: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, request: Any) -> Any:
        with self.lock:
            self.requests += 1
        model = json.loads(request.content)["model"]
        if model == "gpt-4o-fail":
            return httpx.Response(400, json={"error": {"message": self.error_detail, "type": "bad"}})
        return httpx.Response(200, json=_completion(model, self.reply, self.finish_reason))


def _client(server: _Server) -> Any:
    return openai.OpenAI(
        api_key="sk-test", max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(server)),
    )


def _workload(client: Any, prompt: str = PROMPT, stop: str = STOP) -> list[Any]:
    """Three SDK calls: a reply, a tool-call request and a refused request."""
    results = [
        client.chat.completions.create(model="gpt-4o", messages=_messages(prompt), stop=[stop]),
        client.chat.completions.create(model="gpt-4o-tools", messages=_messages(prompt)),
    ]
    with pytest.raises(openai.BadRequestError) as refused:
        client.chat.completions.create(model="gpt-4o-fail", messages=_messages(prompt))
    results.append(refused.value)
    return results


SDK_CALLS = 3


@dataclass
class _Run:
    writer: CapsuleWriter
    server: _Server
    results: list[Any]
    finalized: bool = False

    @property
    def capsule(self) -> Path:
        return self.writer.capsule_dir

    def records(self) -> list[dict[str, Any]]:
        text = (self.capsule / "model-calls.jsonl").read_text()
        return [json.loads(line) for line in text.splitlines() if line]

    def logical(self) -> list[dict[str, Any]]:
        return [r for r in self.records() if r["extensions"][RECORD_ROLE_EXT] == "logical"]


@pytest.fixture(autouse=True)
def _clean_hooks(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_MEDIA", "1")
    uninstall_all()
    yield
    uninstall_all()


@pytest.fixture
def key_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "keyhome"
    load_or_create_digest_key(directory)
    return directory


def _policy(key_dir: Path, level: str, **kwargs: Any) -> RunContentPolicy:
    return resolve_run_content_policy(preview=True, level=level, key_dir=key_dir, **kwargs)


def _run(
    tmp_path: Path, name: str, policy: RunContentPolicy | None,
    workload: Callable[[Any], list[Any]] = _workload, server: _Server | None = None,
) -> _Run:
    server = server or _Server()
    writer = CapsuleWriter(f"run-{name}", tmp_path / name, content_policy=policy)
    writer.open()
    token = install_all(writer, SPAN)
    try:
        results = workload(_client(server))
    finally:
        uninstall_all(token)
    return _Run(writer, server, results)


# ── where content could land ─────────────────────────────────────────────────


def _forms(value: str) -> list[bytes]:
    raw = value.encode()
    digest = hashlib.sha256(raw).hexdigest()
    return [raw, base64.b64encode(raw), digest.encode(), digest.upper().encode()]


def _files(directory: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(directory)): p.read_bytes()
        for p in sorted(directory.rglob("*")) if p.is_file() and not p.is_symlink()
    }


def _present(blob: bytes, canaries: dict[str, str] = CANARIES) -> set[str]:
    return {name for name, value in canaries.items() if any(f in blob for f in _forms(value))}


def _capsule_bytes(run: _Run) -> bytes:
    return b"\n".join(name.encode() + b"\n" + data for name, data in _files(run.capsule).items())


class _SpoolSink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit_event(self, **kwargs: Any) -> None:
        self.events.append(kwargs)


def _spool_bytes(run: _Run) -> bytes:
    sink = _SpoolSink()
    emit_call_events_from_capsule(sink, run.capsule, run_id="r", agent_id="a")  # type: ignore[arg-type]
    assert sink.events, "spool re-emission saw the calls"
    return json.dumps(sink.events).encode()


def _log_bytes(caplog: pytest.LogCaptureFixture) -> bytes:
    return "\n".join(
        f"{r.getMessage()} {r.__dict__!r}" for r in caplog.records
    ).encode()


def _assert_schema_valid(run: _Run) -> None:
    for record in run.records():
        jsonschema.validate(record, SCHEMA)


# ── legacy: unchanged ─────────────────────────────────────────────────────────


def _masked(record: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(record))
    for key in ("model_call_id", "started_at", "finished_at", "duration_ms"):
        out.pop(key, None)
    out["extensions"].pop(LOGICAL_CALL_ID_EXT, None)
    return out


def _masked_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_masked(r) for r in records]


#: Per-call values that differ between any two runs: ids, clock readings, durations.
_VOLATILE = re.compile(
    rb'("(?:model_call_id|started_at|finished_at|' + re.escape(LOGICAL_CALL_ID_EXT.encode())
    + rb')": ?)"[^"]*"|("duration_ms": ?)[0-9.eE+-]+'
)


def _stream_bytes(run: _Run) -> bytes:
    """``model-calls.jsonl`` as stored, with only the per-call volatile values masked."""
    raw = (run.capsule / "model-calls.jsonl").read_bytes()
    return _VOLATILE.sub(lambda m: (m.group(1) or m.group(2)) + b"0", raw)


def test_legacy_policy_records_exactly_what_no_policy_records(tmp_path: Path) -> None:
    baseline = _run(tmp_path, "none", None)
    explicit = _run(tmp_path, "legacy", LEGACY_CONTENT_POLICY)
    resolved = _run(tmp_path, "resolved", resolve_run_content_policy())
    assert len(baseline.records()) == 2 * SDK_CALLS
    for run in (explicit, resolved):
        assert _masked_records(run.records()) == _masked_records(baseline.records())
        assert _stream_bytes(run) == _stream_bytes(baseline)
        assert _files(run.capsule).keys() == _files(baseline.capsule).keys()
        assert not run.writer.content_omission_counts()


def test_legacy_capsule_holds_every_canary(tmp_path: Path) -> None:
    """Positive control: the absence checks below can see each canary."""
    run = _run(tmp_path, "legacy", None)
    assert _present(_capsule_bytes(run)) == set(CANARIES)
    assert list((run.capsule / "outputs").rglob("*.png")), "media bytes are stored"
    assert not any(CONTENT_EXT in r["extensions"] for r in run.records())


# ── full: content plus commitments ────────────────────────────────────────────


def test_forensic_preview_keeps_content_and_adds_commitments(
    tmp_path: Path, key_dir: Path
) -> None:
    policy = _policy(key_dir, "forensic")
    assert policy.retention is ContentRetention.FULL
    legacy = _run(tmp_path, "legacy", None)
    run = _run(tmp_path, "full", policy)

    assert _present(_capsule_bytes(run)) == set(CANARIES)
    assert len(run.records()) == len(legacy.records()) == 2 * SDK_CALLS
    for record, before in zip(run.records(), legacy.records(), strict=True):
        block = record["extensions"].pop(CONTENT_EXT)
        assert _masked(record) == _masked(before), "content is stored as before"
        assert block["retention"] == "full" and block["content_stored"] is True
        assert block["key_id"] == digest_key_id(load_digest_key(key_dir))
        assert "omitted" not in block
        assert len(block["messages"]) == 2
        assert all(_HEX64.match(m["digest"]) for m in block["messages"])
    _assert_schema_valid(run)
    assert not run.writer.content_omission_counts()


# ── minimized: structure and commitments, no content ─────────────────────────


def test_minimized_preview_keeps_no_canary_anywhere(
    tmp_path: Path, key_dir: Path, caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    policy = _policy(key_dir, "standard")
    assert policy.retention is ContentRetention.MINIMIZED
    run = _run(tmp_path, "min", policy)
    finalize_in_process_capsule(
        run.capsule, {"schema_version": "0.1.0", "run_id": "run-min"},
        run_id="run-min", writer=run.writer,
    )

    assert _present(_capsule_bytes(run)) == set()
    assert not list((run.capsule / "outputs").rglob("*.png")), "no media bytes are stored"
    assert _present(_spool_bytes(run)) == set()
    assert _present(_log_bytes(caplog)) == set()
    out, err = capfd.readouterr()
    assert _present((out + err).encode()) == set()
    # The workload got every answer, the refusal included.
    assert run.results[0].choices[0].message.content == REPLY
    assert isinstance(run.results[2], openai.BadRequestError)


def test_minimized_preview_counts_every_call_and_keeps_its_structure(
    tmp_path: Path, key_dir: Path
) -> None:
    run = _run(tmp_path, "min", _policy(key_dir, "standard"))
    records = run.records()

    # Independent counts: one transport record per HTTP request the server saw,
    # one logical record per SDK call the workload made.
    roles = [r["extensions"][RECORD_ROLE_EXT] for r in records]
    assert roles.count("transport") == run.server.requests == SDK_CALLS
    assert roles.count("logical") == len(run.results) == SDK_CALLS
    _assert_schema_valid(run)

    key_id = digest_key_id(load_digest_key(key_dir))
    reply, tool, refused = run.logical()
    for record in records:
        assert record["gen_ai.request.messages"] == []
        assert record["gen_ai.response.choices"] == []
        block = record["extensions"][CONTENT_EXT]
        assert block["retention"] == "minimized" and block["content_stored"] is False
        assert block["key_id"] == key_id and "omitted" not in block
        assert _HEX64.match(block["withheld_digest"])
        assert [m["role"] for m in block["messages"]] == ["system", "user"]
        assert all(_HEX64.match(m["digest"]) for m in block["messages"])
        assert block["messages"][0]["chars"] == len("system") + len(SYSTEM)

    assert reply["gen_ai.request.model"] == "gpt-4o"
    assert reply["gen_ai.usage.input_tokens"] == 11
    assert reply["gen_ai.response.finish_reasons"] == ["stop"]
    assert reply["gen_ai.response.id"] == "chatcmpl-proj"
    assert reply["endpoint"].startswith("https://api.openai.com")
    (choice,) = reply["extensions"][CONTENT_EXT]["choices"]
    assert choice["finish_reason"] == "stop" and _HEX64.match(choice["digest"])
    assert choice["chars"] == len("assistant") + len(REPLY)
    assert "gen_ai.request.stop_sequences" in reply["extensions"][CONTENT_EXT]["withheld"]

    (tool_choice,) = tool["extensions"][CONTENT_EXT]["choices"]
    (call,) = tool_choice["tool_calls"]
    assert call["id"] == "call_1" and call["name"] == "lookup"
    assert _HEX64.match(call["arguments_digest"])

    assert refused["status"] == "error"
    assert refused["error"] == {
        "type": "BadRequestError", "message": WITHHELD_TEXT, "traceback_ref": None,
    }
    withheld = refused["extensions"][CONTENT_EXT]["withheld"]
    assert "error.message" in withheld
    assert "extensions.io.novafabric.sdk_error" in withheld
    assert not run.writer.content_omission_counts()


def test_commitments_match_equal_content_and_differ_on_changed_content(
    tmp_path: Path, key_dir: Path
) -> None:
    policy = _policy(key_dir, "standard")
    first = _run(tmp_path, "a", policy)
    same = _run(tmp_path, "b", policy)
    changed = _run(tmp_path, "c", policy, workload=lambda c: _workload(c, prompt="other prompt"))

    def user_digest(run: _Run) -> str:
        return str(run.logical()[0]["extensions"][CONTENT_EXT]["messages"][1]["digest"])

    assert user_digest(first) == user_digest(same)
    assert user_digest(first) != user_digest(changed)
    other_key = tmp_path / "other-keyhome"
    load_or_create_digest_key(other_key)
    elsewhere = _run(tmp_path, "d", _policy(other_key, "standard"))
    assert (elsewhere.logical()[0]["extensions"][CONTENT_EXT]["key_id"]
            != first.logical()[0]["extensions"][CONTENT_EXT]["key_id"])


@pytest.mark.parametrize("level", ["minimal", "air_gapped", "bogus"])
def test_levels_other_than_forensic_store_no_content(
    tmp_path: Path, key_dir: Path, level: str
) -> None:
    run = _run(tmp_path, level, _policy(key_dir, level))
    assert _present(_capsule_bytes(run)) == set()


# ── fail closed ──────────────────────────────────────────────────────────────


def _no_key(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)


def _bad_length(directory: Path) -> None:
    load_or_create_digest_key(directory)
    (directory / KEY_FILE_NAME).write_bytes(b"\x02" * 40)


def _world_readable(directory: Path) -> None:
    load_or_create_digest_key(directory)
    (directory / KEY_FILE_NAME).chmod(0o644)


def _revoked(directory: Path) -> set[str]:
    return {digest_key_id(load_or_create_digest_key(directory))}


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (_no_key, REASON_KEY_MISSING),
        (_bad_length, REASON_KEY_MALFORMED),
        (_world_readable, REASON_KEY_INSECURE),
        (_revoked, REASON_KEY_REVOKED),
    ],
    ids=["missing", "corrupt", "insecure", "revoked"],
)
@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_an_unusable_key_omits_content_and_commitments(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
    damage: Callable[[Path], Any], reason: str, level: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    directory = tmp_path / "keyhome"
    revoked = damage(directory) or ()
    policy = _policy(directory, level, revoked_key_ids=revoked)
    assert not policy.has_key
    run = _run(tmp_path, "nokey", policy)

    blob = _capsule_bytes(run)
    assert _present(blob) == set(), "no raw fallback"
    assert b'"digest"' not in blob and b"_digest" not in blob, "no unkeyed fallback"
    records = run.records()
    assert len(records) == 2 * SDK_CALLS, "the calls are still recorded"
    for record in records:
        block = record["extensions"][CONTENT_EXT]
        assert block["omitted"] == reason and block["key_id"] is None
        assert block["content_stored"] is False
        assert record["gen_ai.request.messages"] == []
    assert run.writer.content_omission_counts() == {reason: 2 * SDK_CALLS}
    omitted_logs = [r for r in caplog.records
                    if getattr(r, "nova_event", None) == "capture.content_omitted"]
    assert len(omitted_logs) == 2 * SDK_CALLS
    assert {r.levelno for r in omitted_logs} == {logging.DEBUG}
    assert run.results[0].choices[0].message.content == REPLY
    assert _present(_log_bytes(caplog)) == set()
    _assert_schema_valid(run)
    if reason == REASON_KEY_MISSING:
        assert not (directory / KEY_FILE_NAME).exists(), "no key is created on the hot path"


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_a_projection_failure_omits_content_and_commitments(
    tmp_path: Path, key_dir: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str], level: str,
) -> None:
    caplog.set_level(logging.DEBUG)

    def explode(record: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"projection exploded on {PROMPT} {SECRET} {REPLY}")

    monkeypatch.setattr(_content_projection, "_content_block", explode)
    run = _run(tmp_path, "boom", _policy(key_dir, level))

    blob = _capsule_bytes(run)
    assert _present(blob) == set()
    assert b'"digest"' not in blob
    records = run.records()
    assert len(records) == 2 * SDK_CALLS
    for record in records:
        block = record["extensions"][CONTENT_EXT]
        assert block["omitted"] == REASON_PROJECTION_FAILED
        assert block["key_id"] is None and block["messages"] == []
    assert run.writer.content_omission_counts() == {REASON_PROJECTION_FAILED: 2 * SDK_CALLS}
    warned = [r for r in caplog.records
              if getattr(r, "nova_event", None) == "capture.content_projection_failed"]
    assert len(warned) == 1, "warned once per run, counted per record"
    logged = _log_bytes(caplog)
    assert _present(logged) == set() and b"exploded" not in logged
    out, err = capfd.readouterr()
    assert _present((out + err).encode()) == set() and "exploded" not in out + err
    assert run.results[0].choices[0].message.content == REPLY
    _assert_schema_valid(run)


def test_a_record_that_cannot_even_be_skeletonised_is_dropped_and_counted(
    tmp_path: Path, key_dir: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    def explode(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"exploded on {PROMPT}")

    monkeypatch.setattr(_content_projection, "_project", explode)
    monkeypatch.setattr(_content_projection, "_skeleton", explode)
    drops: dict[str, int] = {}

    def workload(client: Any) -> list[Any]:
        results = _workload(client)
        recorder = get_current_recorder()
        assert recorder is not None
        drops.update(recorder.drop_counts)
        return results

    run = _run(tmp_path, "drop", _policy(key_dir, "standard"), workload=workload)
    assert run.records() == []
    assert drops.get("model-calls.jsonl") == 2 * SDK_CALLS
    assert _present(_log_bytes(caplog)) == set()
    assert b"exploded" not in _log_bytes(caplog)
    assert run.results[0].choices[0].message.content == REPLY


# ── concurrent, nested and ended runs ─────────────────────────────────────────


def _tagged(tag: str) -> dict[str, str]:
    return {"prompt": f"canary-prompt-{tag}", "reply": f"canary-reply-{tag}"}


def _tagged_workload(tag: str) -> Callable[[Any], list[Any]]:
    def workload(client: Any) -> list[Any]:
        return [client.chat.completions.create(
            model="gpt-4o", messages=[{"role": "user", "content": f"canary-prompt-{tag}"}],
        )]

    return workload


def test_concurrent_runs_keep_their_own_policies(tmp_path: Path, key_dir: Path) -> None:
    full_writer = CapsuleWriter("run-full", tmp_path / "full",
                                content_policy=_policy(key_dir, "forensic"))
    min_writer = CapsuleWriter("run-min", tmp_path / "min",
                               content_policy=_policy(key_dir, "standard"))
    for w in (full_writer, min_writer):
        w.open()
    started, finished = threading.Barrier(2), threading.Barrier(2)
    released = threading.Event()
    errors: list[BaseException] = []

    def run(writer: CapsuleWriter, tag: str, owner: bool) -> None:
        try:
            server = _Server(reply=f"canary-reply-{tag}")
            token = install_all(writer, SPAN)
            started.wait(timeout=30)
            for _ in range(5):
                _tagged_workload(tag)(_client(server))
            finished.wait(timeout=30)
            if owner:
                released.wait(timeout=30)
            uninstall_all(token)
            if not owner:
                released.set()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            released.set()

    threads = [
        threading.Thread(target=run, args=(full_writer, "full", True)),
        threading.Thread(target=run, args=(min_writer, "min", False)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors

    full_blob = b"".join(_files(full_writer.capsule_dir).values())
    min_blob = b"".join(_files(min_writer.capsule_dir).values())
    assert _present(min_blob, {**_tagged("full"), **_tagged("min")}) == set()
    assert _present(full_blob, _tagged("full")) == {"prompt", "reply"}
    assert _present(full_blob, _tagged("min")) == set(), "no record moved to the other run"
    for w in (full_writer, min_writer):
        logical = [json.loads(x) for x in (w.capsule_dir / "model-calls.jsonl").read_text()
                   .splitlines() if '"logical"' in x]
        assert len(logical) == 5


@pytest.mark.parametrize(("outer_level", "inner_level"),
                         [("forensic", "standard"), ("standard", "forensic")])
def test_a_nested_run_keeps_its_own_policy(
    tmp_path: Path, key_dir: Path, outer_level: str, inner_level: str
) -> None:
    outer = CapsuleWriter("run-outer", tmp_path / "outer",
                          content_policy=_policy(key_dir, outer_level))
    inner = CapsuleWriter("run-inner", tmp_path / "inner",
                          content_policy=_policy(key_dir, inner_level))
    for w in (outer, inner):
        w.open()
    outer_token = install_all(outer, SPAN)
    try:
        _tagged_workload("outer-1")(_client(_Server(reply="canary-reply-outer-1")))
        inner_token = install_all(inner, SPAN)
        try:
            _tagged_workload("inner")(_client(_Server(reply="canary-reply-inner")))
        finally:
            uninstall_all(inner_token)
        _tagged_workload("outer-2")(_client(_Server(reply="canary-reply-outer-2")))
    finally:
        uninstall_all(outer_token)

    outer_blob = b"".join(_files(outer.capsule_dir).values())
    inner_blob = b"".join(_files(inner.capsule_dir).values())
    assert _present(outer_blob, _tagged("inner")) == set(), "the inner run's calls stay inner"
    assert _present(inner_blob, {**_tagged("outer-1"), **_tagged("outer-2")}) == set()
    full_blob, min_blob = (outer_blob, inner_blob) if outer_level == "forensic" else (
        inner_blob, outer_blob)
    full_tags = ["outer-1", "outer-2"] if outer_level == "forensic" else ["inner"]
    min_tags = ["inner"] if outer_level == "forensic" else ["outer-1", "outer-2"]
    for tag in full_tags:
        assert _present(full_blob, _tagged(tag)) == {"prompt", "reply"}
    for tag in min_tags:
        assert _present(min_blob, _tagged(tag)) == set()


def test_a_thread_outliving_its_run_records_into_no_other_run(
    tmp_path: Path, key_dir: Path
) -> None:
    """A call made after its run ended is dropped, never filed under another run's policy."""
    outer = CapsuleWriter("run-outer", tmp_path / "outer",
                          content_policy=_policy(key_dir, "forensic"))
    inner = CapsuleWriter("run-inner", tmp_path / "inner",
                          content_policy=_policy(key_dir, "standard"))
    for w in (outer, inner):
        w.open()
    go = threading.Event()
    errors: list[BaseException] = []

    def late() -> None:
        try:
            go.wait(timeout=30)
            _tagged_workload("late")(_client(_Server(reply="canary-reply-late")))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    outer_token = install_all(outer, SPAN)
    try:
        inner_token = install_all(inner, SPAN)
        thread = threading.Thread(target=late)  # started inside the inner run
        thread.start()
        uninstall_all(inner_token)
        go.set()
        thread.join(timeout=60)
    finally:
        uninstall_all(outer_token)
    assert not errors
    for w in (outer, inner):
        assert _present(b"".join(_files(w.capsule_dir).values()), _tagged("late")) == set()


def test_a_sealed_writer_takes_no_more_records(tmp_path: Path, key_dir: Path) -> None:
    run = _run(tmp_path, "sealed", _policy(key_dir, "forensic"))
    before = run.records()
    run.writer._seal_appends()
    run.writer.append_model_call({"gen_ai.request.messages": [{"role": "user",
                                                                "content": PROMPT}]})
    assert run.records() == before


# ── replay and diff never read missing content as faithful or unchanged ───────


def test_withheld_content_is_not_servable_by_mocked_replay(
    tmp_path: Path, key_dir: Path
) -> None:
    legacy = _run(tmp_path, "legacy", None)
    full = _run(tmp_path, "full", _policy(key_dir, "forensic"))
    minimized = _run(tmp_path, "min", _policy(key_dir, "standard"))
    no_key = _run(tmp_path, "nokey", _policy(tmp_path / "empty", "forensic"))
    assert is_servable(legacy.logical()[0])
    assert is_servable(full.logical()[0])
    assert not is_servable(minimized.logical()[0])
    assert not is_servable(no_key.logical()[0])


def _pairs(a: _Run, b: _Run) -> list[dict[str, Any]]:
    return DiffEngine().compare(a.capsule, b.capsule).model_call_pairs


def test_diff_reports_changed_content_between_minimized_runs(
    tmp_path: Path, key_dir: Path
) -> None:
    policy = _policy(key_dir, "standard")
    first = _run(tmp_path, "a", policy)
    same = _run(tmp_path, "b", policy)
    changed = _run(tmp_path, "c", policy, workload=lambda c: _workload(c, prompt="other prompt"))

    assert [p["changed"] for p in _pairs(first, same)] == [False] * SDK_CALLS
    changed_pairs = _pairs(first, changed)
    assert all(p["changed"] for p in changed_pairs)
    assert all(p.get("content_changed") for p in changed_pairs)


def _gate(a: _Run, b: _Run) -> int:
    """Exit code of ``nova diff --assert-no-regressions``: 0 same, 1 changed, 2 not comparable."""
    for run in (a, b):
        if not run.finalized:
            run_id = run.capsule.name
            finalize_in_process_capsule(
                run.capsule, {"schema_version": "0.1.0", "run_id": run_id},
                run_id=run_id, writer=run.writer,
            )
            run.finalized = True
    result = CliRunner().invoke(
        app, ["diff", str(a.capsule), str(b.capsule), "--assert-no-regressions"]
    )
    return result.exit_code


def test_diff_gate_passes_equal_minimized_runs_and_fails_changed_ones(
    tmp_path: Path, key_dir: Path
) -> None:
    policy = _policy(key_dir, "standard")
    first = _run(tmp_path, "a", policy)
    same = _run(tmp_path, "b", policy)
    changed = _run(tmp_path, "c", policy, workload=lambda c: _workload(c, prompt="other prompt"))
    assert _gate(first, same) == 0
    assert _gate(first, changed) == 1


def test_diff_does_not_call_minimized_runs_without_commitments_unchanged(
    tmp_path: Path, key_dir: Path
) -> None:
    first = _run(tmp_path, "a", _policy(tmp_path / "empty", "standard"))
    second = _run(tmp_path, "b", _policy(tmp_path / "empty", "standard"),
                  workload=lambda c: _workload(c, prompt="other prompt"))
    pairs = _pairs(first, second)
    assert len(pairs) == SDK_CALLS
    for pair in pairs:
        assert pair["content_not_comparable"] == NOT_COMPARABLE_UNAVAILABLE, pair
        assert pair["changed"] is False and pair["content_changed"] is False
    assert _gate(first, second) == 2


def test_diff_sees_runs_that_differ_only_in_stop_sequences(
    tmp_path: Path, key_dir: Path
) -> None:
    policy = _policy(key_dir, "standard")
    first = _run(tmp_path, "a", policy)
    other = _run(tmp_path, "b", policy, workload=lambda c: _workload(c, stop="other stop"))
    reply_a, reply_b = first.logical()[0], other.logical()[0]
    assert reply_a["extensions"][CONTENT_EXT]["messages"] == (
        reply_b["extensions"][CONTENT_EXT]["messages"]), "the messages are the same"
    assert [p["changed"] for p in _pairs(first, other)] == [True, False, False]
    assert _gate(first, other) == 1


def test_diff_sees_runs_that_differ_only_in_a_finish_reason(
    tmp_path: Path, key_dir: Path
) -> None:
    policy = _policy(key_dir, "standard")
    first = _run(tmp_path, "a", policy)
    other = _run(tmp_path, "b", policy, server=_Server(finish_reason="length"))
    reply_a, reply_b = first.logical()[0], other.logical()[0]
    assert reply_a["extensions"][CONTENT_EXT]["messages"] == (
        reply_b["extensions"][CONTENT_EXT]["messages"]), "the messages are the same"
    assert reply_b["gen_ai.response.finish_reasons"] == ["length"]
    assert [p["changed"] for p in _pairs(first, other)] == [True, False, False]
    assert _gate(first, other) == 1


def test_diff_sees_runs_that_differ_only_in_an_error_body(
    tmp_path: Path, key_dir: Path
) -> None:
    policy = _policy(key_dir, "standard")
    first = _run(tmp_path, "a", policy)
    other = _run(tmp_path, "b", policy, server=_Server(error_detail="another refusal"))
    assert first.logical()[2]["error"] == other.logical()[2]["error"], "the stored error is the same"
    assert [p["changed"] for p in _pairs(first, other)] == [False, False, True]
    assert _gate(first, other) == 1


def test_omissions_are_not_a_capture_health_field(tmp_path: Path) -> None:
    """Omission counts stay internal; capture-health.json (forced here) never carries them."""
    policy = _policy(tmp_path / "empty", "standard")
    seen: list[Any] = []

    def workload(client: Any) -> list[Any]:
        results = _workload(client)
        recorder = get_current_recorder()
        assert recorder is not None
        recorder.note_drop("tool-calls.jsonl")  # a drop of another stream forces the report
        seen.append(recorder)
        return results

    run = _run(tmp_path, "health", policy, workload=workload)
    seen[0].finalize_health(run.capsule)
    assert run.writer.content_omission_counts() == {REASON_KEY_MISSING: 2 * SDK_CALLS}
    text = (run.capsule / "capture-health.json").read_text()
    health = json.loads(text)
    assert health["dropped_events"] == {"tool-calls.jsonl": 1}
    assert "model-calls.jsonl" not in text
    assert REASON_KEY_MISSING not in text
    assert "omitted" not in text and "omission" not in text
