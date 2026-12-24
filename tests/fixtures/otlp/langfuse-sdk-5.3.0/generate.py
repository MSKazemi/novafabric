"""Regenerate the Langfuse Python SDK 5.3.0 fixture (synthetic data only).

``langfuse`` is NOT a NovaFabric dependency and no test imports it. In a
throwaway environment, with no network beyond loopback and no credential::

    uv venv -p 3.12 /tmp/lf && uv pip install --python /tmp/lf/bin/python \
        langfuse==5.3.0 openai==3.76.1
    /tmp/lf/bin/python -I generate.py <this directory>

There is no Langfuse server: the prompt object is built here, as the SDK builds it
from the server's answer. The model is a stub on loopback. Spans are serialised
with the encoder the OTLP/HTTP exporter uses; they are not sent over HTTP.
"""

from __future__ import annotations

import http.server
import json
import sys
import threading
from importlib.metadata import version
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nvidia_pb  # noqa: E402
from langfuse import Langfuse, propagate_attributes  # noqa: E402
from langfuse.api import Prompt_Text  # noqa: E402
from langfuse.model import TextPromptClient  # noqa: E402
from langfuse.openai import OpenAI  # noqa: E402
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (  # noqa: E402
    InMemorySpanExporter,
)

PINNED = "5.3.0"
WHEEL_SHA256 = "sha256:06a9c8971116227394d44f4d616b3c4c21508213b72d4802f0eaa8da96badbce"
MODEL = "synthetic-model"
QUESTION = [{"role": "user", "content": "CANARY-PROMPT"}]


class _Stub(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps({
            "id": "resp-1", "object": "chat.completion", "created": 0, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "CANARY-RESPONSE"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


def main() -> None:
    installed = version("langfuse")
    if installed != PINNED:
        raise SystemExit(f"this fixture is pinned to langfuse {PINNED}, found {installed}")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    memory, provider = InMemorySpanExporter(), TracerProvider()
    langfuse = Langfuse(
        public_key="pk-fixture", secret_key="sk-fixture", base_url="http://127.0.0.1:9",
        tracer_provider=provider, span_exporter=memory)
    prompt = TextPromptClient(Prompt_Text(
        name="reviews/movie-critic", version=3, prompt="Judge {{film}}", config={},
        labels=["production"], tags=[], type="text"))

    def run() -> None:
        observe = langfuse.start_as_current_observation
        with observe(name="run", as_type="span"):
            with observe(name="linked", as_type="generation", model=MODEL, prompt=prompt,
                         input=QUESTION, model_parameters={"temperature": 0.2}) as generation:
                generation.update(output="CANARY-RESPONSE",
                                  usage_details={"input": 12, "output": 7})
            OpenAI(api_key="x", base_url=f"http://127.0.0.1:{server.server_port}").chat \
                .completions.create(model=MODEL, messages=QUESTION, langfuse_prompt=prompt)
            with propagate_attributes(prompt=prompt), provider.get_tracer(
                "third-party", "1.0"
            ).start_as_current_span("chat", attributes={
                "gen_ai.operation.name": "chat", "gen_ai.request.model": MODEL,
                "gen_ai.usage.input_tokens": 12, "gen_ai.usage.output_tokens": 7}):
                pass
            with observe(name="lookup", as_type="tool", input={"q": "CANARY-ARGUMENT"}) as tool:
                tool.update(output="CANARY-RESULT")

    def fail() -> None:
        with langfuse.start_as_current_observation(
                name="failed", as_type="generation", model=MODEL) as generation:
            generation.update(level="ERROR", status_message="CANARY-ERRORTEXT")

    files = {}
    for name, action in {"run.pb": run, "failed.pb": fail}.items():
        memory.clear()
        action()
        langfuse.flush()
        body = encode_spans(memory.get_finished_spans()).SerializeToString()
        files[name] = nvidia_pb.normalise([body])
    server.shutdown()
    nvidia_pb.write_manifest(Path(sys.argv[1]).resolve(), {
        "name": "langfuse", "version": installed, "license": "MIT",
        "wheel_sha256": WHEEL_SHA256}, files)


if __name__ == "__main__":
    main()
