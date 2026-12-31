"""Capture of ``InvokeAgentRuntime``, the call of Amazon Bedrock AgentCore (experimental).

Reached through :func:`novafabric.adapters.bedrock_agentcore.wrap_client` on a
``boto3`` ``bedrock-agentcore`` client. The response body is a byte stream in a format
the agent chooses (JSON, ``text/event-stream``, anything else), so it is not
interpreted: the caller gets a ``StreamingBody`` with the same bytes, and the capsule
closes where reading it ends. One record per call goes to
``agentcore-invocations.jsonl``; request and response bodies follow the capture level.

Parameters and response fields are those of the ``bedrock-agentcore`` service model
(2024-02-28). The service reports no model name and no token usage, so none is recorded.
"""
from __future__ import annotations

import contextlib
import io
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from novafabric.adapters._capsule import AdapterCapture, ReplayedRun, begin_capture
from novafabric.adapters._streaming import ABANDONED, Closer, close_when_collected, record_outcome
from novafabric.adapters.bedrock_agentcore import _digest_fields, _in_flight
from novafabric.capture._content_policy import allows_unkeyed_digests
from novafabric.capture.content_digest import cached_digest_key, keyed_digest
from novafabric.capture.event_recorder import entered_scope
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.record import _payloads_enabled
from novafabric.otel.content_gate import bound_name

_FRAMEWORK = "bedrock-agentcore-runtime"
_INVOCATIONS_FILE = "agentcore-invocations.jsonl"
_EXTENSION = "com.amazonaws.bedrock_agentcore"
_BODY_DOMAIN = "bedrock.agentcore.body.v1"
_SESSION_DOMAIN = "bedrock.agentcore.session.v1"
#: Most bytes of one body that are kept for the record; a longer one is only counted.
BODY_MAX_BYTES = 1024 * 1024


class _Body:
    """The bytes of one body as they pass, up to :data:`BODY_MAX_BYTES`."""

    def __init__(self) -> None:
        self.size = 0
        self._kept: bytearray | None = bytearray()

    def add(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self._kept is None:
            return
        if self.size > BODY_MAX_BYTES:
            self._kept = None
        else:
            self._kept += chunk

    def value(self) -> tuple[Any, str | None]:
        """The body as JSON or text, or why it is not kept."""
        if self._kept is None:
            return None, f"the body is over the {BODY_MAX_BYTES}-byte limit"
        try:
            text = bytes(self._kept).decode("utf-8")
        except UnicodeDecodeError:
            return None, "the body is not UTF-8 text"
        try:
            return json.loads(text), None
        except (ValueError, RecursionError):
            return text, None


def _request_body(payload: Any) -> tuple[_Body | None, str | None]:
    """The request body, or why it cannot be read without taking it from the caller."""
    body = _Body()
    if isinstance(payload, str):
        body.add(payload.encode("utf-8", "replace"))
    elif isinstance(payload, bytes | bytearray):
        body.add(bytes(payload))
    else:
        return None, "the payload is not bytes, so it was not read"
    return body, None


class _Invocation:
    """One call: what :class:`Closer` drives, writing the record before the capsule."""

    def __init__(self, cap: AdapterCapture | ReplayedRun, kwargs: dict[str, Any]) -> None:
        self.cap = cap
        self.response: dict[str, Any] = {}
        #: The response body as the caller reads it; ``None`` until there is one to read.
        self.received: _Body | None = None
        self.complete = False
        self._request: tuple[_Body | None, str | None] = (None, None)
        self._kwargs = {
            key: kwargs.get(key) for key in ("qualifier", "contentType", "runtimeSessionId")
        }
        self._agent = _agent_name(kwargs)
        with self._guarded():
            self._request = _request_body(kwargs.get("payload"))

    @property
    def hook_token(self) -> str:
        return str(getattr(self.cap, "hook_token", ""))

    def fail(self, exc: BaseException) -> None:
        self.cap.fail(exc)

    def mark_partial(self, reason: str) -> None:
        self.cap.mark_partial(reason)

    def finish(self) -> None:
        if isinstance(self.cap, AdapterCapture):
            with self._guarded():
                self._write(self.cap)
        self.cap.finish()

    @contextlib.contextmanager
    def _guarded(self) -> Any:
        """A record that cannot be made is counted and said, never raised to the caller."""
        try:
            yield
        except Exception as exc:  # noqa: BLE001 -- capture must never block the workload
            note_capture_failure(_FRAMEWORK, _INVOCATIONS_FILE, exc)
            if isinstance(self.cap, AdapterCapture):
                self.cap.tags["dropped_invocations"] = "1"

    def _write(self, cap: AdapterCapture) -> None:
        keep = _payloads_enabled(cap.writer) or not allows_unkeyed_digests(cap.writer)
        response = self.response
        record: dict[str, Any] = {
            "operation": "InvokeAgentRuntime",
            "agent_runtime": self._agent,
            "qualifier": self._kwargs["qualifier"],
            "request_content_type": self._kwargs["contentType"],
            "response_content_type": response.get("contentType"),
            "status_code": response.get("statusCode"),
            "trace_id": response.get("traceId"),
            "response_complete": self.complete,
        }
        session = response.get("runtimeSessionId") or self._kwargs["runtimeSessionId"]
        if isinstance(session, str) and session:
            # Whoever holds a session id and the permission can continue the session.
            with contextlib.suppress(Exception):  # no key: the id is left out
                digest = keyed_digest(cached_digest_key(), session, domain=_SESSION_DOMAIN)
                record["session_digest"] = f"hmac-sha256:{digest}"
        content: list[str] = []
        sent, not_read = self._request
        for name, body, reason in (("request", sent, not_read), ("response", self.received, None)):
            if body is None:
                if reason is not None:
                    record[f"{name}_omitted"] = reason
                continue
            record[f"{name}_bytes"] = body.size
            value, reason = body.value()
            if reason is not None:
                record[f"{name}_omitted"] = reason
            elif keep:
                record[f"{name}_body"] = value
                content.append(f"{name}_body")
            else:
                record[f"{name}_digest"] = _digest_fields(value, noun="body", domain=_BODY_DOMAIN)
        cap.writer.append_jsonl(_INVOCATIONS_FILE, record, content=content)
        cap.extensions[_EXTENSION] = {"invocations_ref": _INVOCATIONS_FILE}


class _Tee:
    """The stream under the caller's ``StreamingBody``: the same bytes, seen once.

    ``with body as stream:`` hands this object to the caller in place of the ``urllib3``
    response, so every way that response gives out its bytes is here. A name that is
    not about reading is answered by that response itself.
    """

    def __init__(self, inner: Any, run: _Invocation, closer: Closer, scope: Any) -> None:
        self._inner = inner
        self._run = run
        self._closer = closer
        self._scope = scope

    def _pull(self, read: Callable[..., bytes], amt: int | None, *, whole: bool) -> bytes:
        """One read of the service's body, recorded; *whole* when it asks for all of it."""
        token = _in_flight.set(True)
        try:
            with entered_scope(self._scope):
                chunk = read() if amt is None else read(amt)
        except BaseException as exc:
            record_outcome(self._run, exc)
            self._closer.close()
            raise
        finally:
            _in_flight.reset(token)
        with self._run._guarded():
            if self._run.received is not None:
                self._run.received.add(chunk)
        if whole or (not chunk and amt != 0):
            self._run.complete = True
            self._closer.close()
        return chunk

    def read(self, amt: int | None = None) -> bytes:
        if amt is not None and amt < 0:
            amt = None
        return self._pull(self._inner.read, amt, whole=amt is None)

    def read1(self, amt: int | None = None) -> bytes:
        """What has arrived, without waiting for *amt* bytes."""
        source = getattr(getattr(self._inner, "_raw_stream", None), "read1", None)
        if source is None:  # urllib3 1.x has none
            return self.read(8192 if amt is None else amt)
        return self._pull(source, amt, whole=False)

    def stream(self, amt: int | None = 65536) -> Iterator[bytes]:
        while chunk := self.read1(amt):
            yield chunk

    read_chunked = stream

    def readline(self, limit: int = -1) -> bytes:
        line = bytearray()
        while limit < 0 or len(line) < limit:
            byte = self.read(1)
            line += byte
            if byte in (b"", b"\n"):
                break
        return bytes(line)

    def __iter__(self) -> Iterator[bytes]:
        pending = b""
        for chunk in self.stream():
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                yield line + b"\n"
        if pending:
            yield pending

    def __next__(self) -> bytes:
        if line := self.readline():
            return line
        raise StopIteration

    @property
    def data(self) -> bytes:
        return self.read()

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        chunk = self.read(len(view))
        view[: len(chunk)] = chunk
        return len(chunk)

    def readlines(self) -> list[bytes]:
        return io.BytesIO(self.read()).readlines()

    def close(self) -> None:
        try:
            close = getattr(self._inner, "close", None)
            if callable(close):
                close()
        finally:
            self._closer.close(partial=ABANDONED)

    def __getattr__(self, name: str) -> Any:
        return getattr(getattr(self._inner, "_raw_stream", self._inner), name)


def _agent_name(kwargs: dict[str, Any]) -> str:
    """The runtime's own name: the end of the ARN, so no account id is recorded."""
    arn = str(kwargs.get("agentRuntimeArn") or "")
    return bound_name(arn.rsplit("/", 1)[-1].rsplit(":", 1)[-1] or "agent")


def invoke_agent_runtime(
    method: Callable[..., dict[str, Any]], data_dir: Path, kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Call *method* and capture the run until its response body has been read.

    The capsule is ``success`` when the body was read to its end, ``failure`` when the
    call or a read raised (the error still propagates) and ``partial`` when the body was
    closed or dropped unread. What the agent said inside a successful response is not
    judged.
    """
    if _in_flight.get():
        return method(**kwargs)
    cap = begin_capture(framework=_FRAMEWORK, run_name=_agent_name(kwargs), data_dir=data_dir)
    if not isinstance(cap, AdapterCapture | ReplayedRun):
        return method(**kwargs)
    if isinstance(cap, AdapterCapture):
        # Mocked replay serves no AgentCore call, so a re-run would invoke the deployed
        # agent for real. Without the invocation record replay refuses the capsule.
        cap.invocation = None
    run = _Invocation(cap, kwargs)
    cap.tags["agent_runtime"] = _agent_name(kwargs)
    try:
        response = method(**kwargs)
    except BaseException as exc:
        record_outcome(run, exc)
        run.finish()
        raise
    closer = Closer(run)
    scope = closer.detach_scope()
    run.response = response
    inner = response.get("response")
    if not callable(getattr(inner, "read", None)):
        closer.close(partial="the response has no body that can be read")
        return response
    from botocore.response import StreamingBody

    run.received = _Body()
    body = StreamingBody(_Tee(inner, run, closer, scope), None)
    close_when_collected(body, closer)
    return {**response, "response": body}
