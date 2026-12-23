"""Regenerate the NeMo Agent Toolkit 1.10.0 interop fixture (synthetic data only).

``nvidia-nat`` is NOT a NovaFabric dependency and no test imports it. In a
throwaway environment, with no network beyond loopback, model or credential::

    uv venv -p 3.12 /tmp/nat && uv pip install --python /tmp/nat/bin/python \
        nvidia-nat-core==1.10.0 nvidia-nat-opentelemetry==1.10.0
    DO_NOT_TRACK=1 NAT_TELEMETRY_ENABLED=false /tmp/nat/bin/python -I generate.py <this directory>

Two workflows of plain Python functions. ``workflow.pb``: a function that
succeeds and one that raises. ``guardrails.pb``: three guardrail steps, emitted
with the toolkit's ``trace_middleware(..., guardrail=True)`` as its guardrails
middleware does: one that passes, one that reports ``blocked`` and one whose
rail raises. The toolkit's own ``otelcollector`` exporter sends the spans over
OTLP/HTTP to a capture server on loopback. No model and no framework plugin is
involved, so no LLM or framework tool span is produced, and no real rail runs.
"""

from __future__ import annotations

import asyncio
import http.server
import sys
import threading
from importlib.metadata import version
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nat.plugins.opentelemetry.register as otel  # noqa: E402
import nvidia_pb  # noqa: E402
from nat.builder.builder import Builder  # noqa: E402
from nat.builder.function_info import FunctionInfo  # noqa: E402
from nat.builder.workflow_builder import WorkflowBuilder  # noqa: E402
from nat.cli.register_workflow import register_function  # noqa: E402
from nat.data_models.config import Config, GeneralConfig  # noqa: E402
from nat.data_models.function import FunctionBaseConfig  # noqa: E402
from nat.middleware.telemetry import trace_middleware  # noqa: E402
from nat.runtime.session import SessionManager  # noqa: E402

PINNED = "1.10.0"
#: sha256 of the py3-none-any wheels the committed files were generated with.
WHEEL_SHA256 = {
    "nvidia-nat-core": "sha256:2194f2e116b484b48c1c25681cd1fbaf8276882fbf17da14ff9e9037a8a1c90b",
    "nvidia-nat-opentelemetry": "sha256:639a477a5e59a6dc2d5a9ecff4caf4c93a638f6006adf3b8330c0617df95d328",
}

BODIES: list[bytes] = []


class _Capture(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        BODIES.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


class ReadMetrics(FunctionBaseConfig, name="read_metrics"):
    pass


class SearchLogs(FunctionBaseConfig, name="search_logs"):
    pass


class SyntheticAgent(FunctionBaseConfig, name="synthetic_agent"):
    pass


@register_function(config_type=ReadMetrics)
async def _read_metrics(config: ReadMetrics, builder: Builder):  # type: ignore[no-untyped-def]
    async def call(q: str) -> str:
        return "CANARY-RESULT"

    yield FunctionInfo.from_fn(call, description="synthetic")


@register_function(config_type=SearchLogs)
async def _search_logs(config: SearchLogs, builder: Builder):  # type: ignore[no-untyped-def]
    async def call(q: str) -> str:
        raise ValueError("CANARY-ERRORTEXT")

    yield FunctionInfo.from_fn(call, description="synthetic")


@register_function(config_type=SyntheticAgent)
async def _agent(config: SyntheticAgent, builder: Builder):  # type: ignore[no-untyped-def]
    ok = await builder.get_function("read_metrics")
    failing = await builder.get_function("search_logs")

    async def call(q: str) -> str:
        await ok.ainvoke(q)
        try:
            await failing.ainvoke(q)
        except ValueError:
            pass
        return "CANARY-RESPONSE"

    yield FunctionInfo.from_fn(call, description="synthetic")


class GuardedAgent(FunctionBaseConfig, name="guarded_agent"):
    pass


@register_function(config_type=GuardedAgent)
async def _guarded(config: GuardedAgent, builder: Builder):  # type: ignore[no-untyped-def]
    def rail(name: str, status: str | None = None, fails: bool = False) -> None:
        with trace_middleware(
            name, input_data="CANARY-PROMPT", function_name="guarded_agent", guardrail=True
        ) as trace:
            if fails:
                raise RuntimeError("CANARY-ERRORTEXT")
            if status:
                trace.status = status

    async def call(q: str) -> str:
        rail("guardrails.input")
        rail("guardrails.output", status="blocked")
        try:
            rail("guardrails.output.stream", fails=True)
        except RuntimeError:
            pass
        return "CANARY-RESPONSE"

    yield FunctionInfo.from_fn(call, description="synthetic")


async def _run(endpoint: str, workflow: FunctionBaseConfig, functions: dict[str, Any]) -> None:
    exporter = otel.OtelCollectorTelemetryExporter(project="synthetic-agent", endpoint=endpoint)
    config = Config(
        general=GeneralConfig(telemetry={"tracing": {"otel": exporter}}),
        functions=functions,
        workflow=workflow,
    )
    async with WorkflowBuilder.from_config(config) as builder:
        sessions = await SessionManager.create(config=config, shared_builder=builder)
        async with sessions.run("CANARY-PROMPT") as runner:
            await runner.result()
        await asyncio.sleep(1)
        await sessions.shutdown()


def main() -> None:
    for package in WHEEL_SHA256:
        if version(package) != PINNED:
            raise SystemExit(f"this fixture is pinned to {package} {PINNED}")
    dest = Path(sys.argv[1]).resolve()
    server = http.server.HTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = f"http://127.0.0.1:{server.server_port}/v1/traces"
    runs: dict[str, tuple[FunctionBaseConfig, dict[str, Any]]] = {
        "workflow.pb": (
            SyntheticAgent(),
            {"read_metrics": ReadMetrics(), "search_logs": SearchLogs()},
        ),
        "guardrails.pb": (GuardedAgent(), {}),
    }
    files = {}
    for name, (workflow, functions) in runs.items():
        BODIES.clear()
        asyncio.run(_run(endpoint, workflow, functions))
        files[name] = nvidia_pb.normalise(BODIES)
    server.shutdown()
    producer = {
        "name": "nvidia-nat-opentelemetry",
        "version": PINNED,
        "license": "Apache-2.0",
        "wheel_sha256": WHEEL_SHA256,
    }
    nvidia_pb.write_manifest(dest, producer, files)


if __name__ == "__main__":
    main()
