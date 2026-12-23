"""Regenerate the NeMo Relay 0.11.3 and 1.0.1 interop fixtures (synthetic data only).

``nemo-relay`` is NOT a NovaFabric dependency and nothing in the test suite
imports it: the tests read the committed files. Regenerate in a throwaway
environment, with no network::

    uv venv /tmp/relay && uv pip install --python /tmp/relay/bin/python nemo-relay==0.11.3   # or 1.0.1
    /tmp/relay/bin/python generate.py <this directory>

The script drives one scenario with no model, network or credential, keeps every
projection Relay produces from it (ATOF, ATIF, three OTLP flavours), then
replaces run-specific ids and times so a second run writes the same bytes.
``CANARY-*`` strings mark each content-bearing input, so a test can say which
source field reached which output. ``expected-ledger.json`` is written by hand
from the scenario below and is never generated from producer output.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Any

#: Release -> sha256 of the manylinux x86_64 wheel its committed files were generated with.
PINNED = {
    "0.11.3": "sha256:b7e2cf923606ea8ffd8f40b9022da196ad4d7ceb02249e35174276ae3e25df68",
    "1.0.1": "sha256:04eb3661df7ccf6e438a2d7b014fa2896bdf872262f77394cec5df1a0420ece8",
}
OTLP_KINDS = ("gen_ai", "openinference", "full")

# ── scenario ─────────────────────────────────────────────────────────────────


def run_scenario(out: Path) -> list[str]:
    """Drive Relay once, writing raw exports to *out*; return which tool bodies ran."""
    import nemo_relay
    from nemo_relay.codecs import OpenAIChatCodec

    body_ran: list[str] = []
    atof_cfg = nemo_relay.AtofExporterConfig()
    atof_cfg.output_directory = str(out)
    atof_cfg.filename = "atof.jsonl"
    atof = nemo_relay.AtofExporter(atof_cfg)
    atof.register("atof")
    atif = nemo_relay.AtifExporter(
        "synthetic-session-1", "synthetic-agent", "1.0.0", model_name="synthetic-model"
    )
    atif.register("atif")
    otel = []
    for kind in OTLP_KINDS:
        sink = nemo_relay.OpenTelemetryFileSinkConfig(kind, str(out), filename=f"otlp-{kind}.jsonl")
        subscriber = nemo_relay.OpenTelemetrySubscriber(sink)
        subscriber.register(f"otel-{kind}")
        otel.append(subscriber)

    def request_for(call_id: str, name: str) -> dict[str, Any]:
        arguments = json.dumps({"q": "CANARY-REQUESTED-ARGS"})
        return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}

    async def model(_request: object) -> dict[str, Any]:
        message = {
            "role": "assistant",
            "content": "CANARY-RESPONSE",
            "tool_calls": [
                request_for("call-ok", "read_metrics"),
                request_for("call-fail", "search_logs"),
                request_for("call-denied", "delete_volume"),
                request_for("call-never", "restart_node"),
            ],
        }
        return {
            "id": "resp-1",
            "object": "chat.completion",
            "model": "synthetic-model",
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
        }

    def ok(_args: object) -> object:
        body_ran.append("call-ok")
        return nemo_relay.ToolExecutionResult({"value": "CANARY-RESULT"})

    def boom(_args: object) -> object:
        body_ran.append("call-fail")
        raise ValueError("CANARY-ERRORTEXT")

    def never_runs(_args: object) -> object:
        body_ran.append("call-denied")
        return nemo_relay.ToolExecutionResult({})

    def deny(name: str, _args: object) -> str | None:
        return "CANARY-DENYREASON" if name == "delete_volume" else None

    async def main() -> None:
        nemo_relay.guardrails.register_tool_conditional_execution("deny-delete", 10, deny)
        meta = {"note": "CANARY-META"}
        args = {"q": "CANARY-ARGS"}
        with nemo_relay.scope.scope("synthetic-agent", nemo_relay.ScopeType.Agent, metadata=meta):
            prompt = {"role": "user", "content": "CANARY-PROMPT"}
            await nemo_relay.llm.execute(
                "openai",
                nemo_relay.LLMRequest(
                    {"authorization": "CANARY-HEADER"},
                    {"model": "synthetic-model", "messages": [prompt]},
                ),
                model,
                model_name="synthetic-model",
                codec=OpenAIChatCodec(),
                response_codec=OpenAIChatCodec(),
            )
            await nemo_relay.tools.execute("read_metrics", args, ok, tool_call_id="call-ok")
            for name, body, call_id in (
                ("search_logs", boom, "call-fail"),
                ("delete_volume", never_runs, "call-denied"),
            ):
                try:
                    await nemo_relay.tools.execute(name, args, body, tool_call_id=call_id)
                except (ValueError, RuntimeError):
                    pass  # the scenario expects both to raise
            nemo_relay.scope.event("approval.denied", data={"tool_call_id": "call-never"})
            # A tool that starts and never reports an end.
            nemo_relay.tools.call("tail_stream", args, tool_call_id="call-open")

    asyncio.run(main())
    atof.force_flush()
    for subscriber in otel:
        subscriber.force_flush()
    (out / "atif.json").write_text(atif.export_json())
    atof.shutdown()
    for subscriber in otel:
        subscriber.shutdown()
    return body_ran


# ── normalisation ────────────────────────────────────────────────────────────

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}")
_ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)")
_BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)
_BASE_NANOS = int(_BASE.timestamp()) * 1_000_000_000
_NANO_KEYS = ("startTimeUnixNano", "endTimeUnixNano", "timeUnixNano")
_ID_KEYS = {"traceId": 32, "spanId": 16, "parentSpanId": 16}


class _Ids:
    """Replace each distinct value by its order of first appearance."""

    def __init__(self) -> None:
        self.seen: dict[str, int] = {}

    def number(self, value: str) -> int:
        return self.seen.setdefault(value, len(self.seen) + 1)


def _walk(node: Any):  # type: ignore[no-untyped-def]
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _normalise_text(text: str, uuids: _Ids) -> str:
    """UUIDs by first appearance; ISO times by their rank within the file."""
    text = _UUID.sub(lambda m: f"00000000-0000-7000-8000-{uuids.number(m[0]):012d}", text)
    times = sorted({m[0] for m in _ISO.finditer(text)})
    ranked = {
        t: (_BASE + timedelta(milliseconds=i)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "+00:00"
        for i, t in enumerate(times)
    }
    return _ISO.sub(lambda m: ranked[m[0]], text)


def _normalise_otlp(payload: dict[str, Any], ids: dict[str, _Ids]) -> None:
    nodes = list(_walk(payload))
    nanos = sorted({int(n[k]) for n in nodes for k in _NANO_KEYS if k in n})
    ranked = {v: str(_BASE_NANOS + i * 1_000_000) for i, v in enumerate(nanos)}
    for node in nodes:
        for key in _NANO_KEYS:
            if key in node:
                node[key] = ranked[int(node[key])]
        for key, width in _ID_KEYS.items():
            if node.get(key):
                kind = "trace" if key == "traceId" else "span"
                node[key] = f"{ids[kind].number(node[key]):0{width}x}"
        # Attribute order is not stable between runs; the sort is stable, so a
        # repeated key keeps its relative order (and therefore which one wins).
        if isinstance(node.get("attributes"), list):
            node["attributes"].sort(key=lambda a: a["key"])


def _normalise_atif(trajectory: dict[str, Any]) -> None:
    """``extra.invocation`` times are epoch floats; renumber them in document order."""
    invocations = [
        n for n in _walk(trajectory) if "start_timestamp" in n and "end_timestamp" in n
    ]
    for index, node in enumerate(invocations):
        node["start_timestamp"] = _BASE.timestamp() + (2 * index) / 1000
        node["end_timestamp"] = _BASE.timestamp() + (2 * index + 1) / 1000


def _dump(value: Any, *, indent: int | None = 1) -> str:
    return json.dumps(value, indent=indent, sort_keys=True) + "\n"


def write_fixture(raw: Path, dest: Path) -> dict[str, str]:
    """Normalise the raw exports into *dest*; return ``{file name: sha256}``."""
    uuids = _Ids()
    otlp_ids = {"trace": _Ids(), "span": _Ids()}
    files: dict[str, str] = {}

    atof = _normalise_text((raw / "atof.jsonl").read_text(), uuids)
    files["atof.jsonl"] = "".join(
        _dump(json.loads(line), indent=None) for line in atof.splitlines()
    )
    atif = json.loads(_normalise_text((raw / "atif.json").read_text(), uuids))
    _normalise_atif(atif)
    files["atif.json"] = _dump(atif)
    for kind in OTLP_KINDS:
        (line,) = (raw / f"otlp-{kind}.jsonl").read_text().splitlines()
        payload = json.loads(_normalise_text(line, uuids))
        _normalise_otlp(payload, otlp_ids)
        files[f"otlp-{kind}.json"] = _dump(payload)

    digests = {}
    for name, text in files.items():
        (dest / name).write_text(text)
        digests[name] = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    return digests


def main() -> None:
    installed = version("nemo-relay")
    if installed not in PINNED:
        raise SystemExit(f"fixtures are pinned to nemo-relay {sorted(PINNED)}, found {installed}")
    dest = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp)
        body_ran = run_scenario(raw)
        digests = write_fixture(raw, dest)
    ledger = dest / "expected-ledger.json"
    digests[ledger.name] = "sha256:" + hashlib.sha256(ledger.read_bytes()).hexdigest()
    manifest = {
        "producer": {
            "name": "nemo-relay",
            "version": installed,
            "license": "Apache-2.0",
            "wheel_sha256": PINNED[installed],
        },
        "formats": {"atof_version": "0.1", "atif_schema_version": "ATIF-v1.7"},
        "tool_bodies_that_ran": body_ran,
        "sha256": digests,
    }
    (dest / "MANIFEST.json").write_text(_dump(manifest))


if __name__ == "__main__":
    main()
