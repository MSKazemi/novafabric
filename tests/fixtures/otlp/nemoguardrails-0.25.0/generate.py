"""Regenerate the NeMo Guardrails 0.25.0 interop fixture (synthetic data only).

``nemoguardrails`` is NOT a NovaFabric dependency and no test imports it. In a
throwaway environment, with no network beyond loopback and no credential::

    uv venv -p 3.12 /tmp/gr && uv pip install --python /tmp/gr/bin/python \
        nemoguardrails==0.25.0 opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
    NEMO_GUARDRAILS_NO_USAGE_STATS=1 DO_NOT_TRACK=1 NVIDIA_API_KEY=not-a-key \
        /tmp/gr/bin/python -I generate.py <this directory>

Both engines are driven: ``LLMRails`` with the library's ``FakeLLMModel``, and
``IORails`` (the default ``Guardrails`` engine) against a stub OpenAI-compatible
server on loopback. No real model is called. Spans are serialised with the same
encoder the OTLP/HTTP exporter uses; they are not sent over HTTP.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import sys
import threading
from importlib.metadata import version
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nvidia_pb  # noqa: E402
from nemoguardrails import Guardrails, LLMRails, RailsConfig  # noqa: E402
from nemoguardrails.testing.fake_model import FakeLLMModel  # noqa: E402
from opentelemetry import trace  # noqa: E402
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (  # noqa: E402
    InMemorySpanExporter,
)

PINNED = "0.25.0"
#: sha256 of the py3-none-any wheel the committed files were generated with.
WHEEL_SHA256 = "sha256:a138e8770d2d8889d4c0c0d989dc9801a3687e285924f5fa6a4ff0c8c8b6100e"
REFUSAL_PROMPT = "Block? {{ user_input }}"
USAGE = {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}


class _Stub(http.server.BaseHTTPRequestHandler):
    """Answers the self-check with "No" and every other request with the response canary."""

    def do_POST(self) -> None:  # noqa: N802
        request = self.rfile.read(int(self.headers["Content-Length"])).decode()
        answer = "No" if "Block?" in request else "CANARY-RESPONSE"
        body = json.dumps(
            {
                "id": "resp-1",
                "object": "chat.completion",
                "created": 0,
                "model": "synthetic-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": answer},
                    }
                ],
                "usage": USAGE,
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


def _config(*, models: list[dict[str, Any]], content: bool) -> RailsConfig:
    return RailsConfig.from_content(
        config={
            "models": models,
            "tracing": {
                "enabled": True,
                "adapters": [{"name": "OpenTelemetry"}],
                "enable_content_capture": content,
            },
            "rails": {"input": {"flows": ["self check input"]}},
            "prompts": [{"task": "self_check_input", "content": REFUSAL_PROMPT}],
        }
    )


MESSAGES = [{"role": "user", "content": "CANARY-PROMPT"}]


def _llmrails(responses: list[str], *, content: bool = False) -> None:
    llm = FakeLLMModel(
        responses=responses, should_return_token_usage=True, token_usage=[USAGE] * len(responses)
    )
    LLMRails(_config(models=[], content=content), llm=llm).generate(messages=MESSAGES)


def _iorails(port: int) -> None:
    model = {
        "type": "main",
        "engine": "nim",
        "model": "synthetic-model",
        "parameters": {"base_url": f"http://127.0.0.1:{port}/v1"},
    }

    async def run() -> None:
        # The synchronous ``generate`` turns tracing off, so only the async path is traced.
        async with Guardrails(_config(models=[model], content=False)) as rails:
            await rails.generate_async(messages=MESSAGES)

    asyncio.run(run())


def main() -> None:
    installed = version("nemoguardrails")
    if installed != PINNED:
        raise SystemExit(f"this fixture is pinned to nemoguardrails {PINNED}, found {installed}")
    dest = Path(sys.argv[1]).resolve()

    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    trace.set_tracer_provider(provider)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    runs = {
        "llmrails-allowed.pb": lambda: _llmrails(["No", "CANARY-RESPONSE"]),
        "llmrails-refused.pb": lambda: _llmrails(["Yes"]),
        "llmrails-content.pb": lambda: _llmrails(["No", "CANARY-RESPONSE"], content=True),
        "iorails-allowed.pb": lambda: _iorails(server.server_port),
    }
    files = {}
    for name, run in runs.items():
        memory.clear()
        run()
        body = encode_spans(memory.get_finished_spans()).SerializeToString()
        files[name] = nvidia_pb.normalise([body])
    server.shutdown()
    producer = {
        "name": "nemoguardrails",
        "version": installed,
        "license": "Apache-2.0",
        "wheel_sha256": WHEEL_SHA256,
    }
    nvidia_pb.write_manifest(dest, producer, files)


if __name__ == "__main__":
    main()
