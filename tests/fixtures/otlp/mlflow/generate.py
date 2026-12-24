"""Record the MLflow 3.19.0 OTLP export (synthetic data only). NOT YET RUN.

``mlflow`` is not a NovaFabric dependency and no test imports it. In a throwaway
environment, with no network beyond loopback and no credential::

    uv venv -p 3.12 /tmp/mlf && uv pip install --python /tmp/mlf/bin/python \
        mlflow==3.19.0 opentelemetry-exporter-otlp-proto-http
    cd "$(mktemp -d)" && env -i PATH="$PATH" HOME="$PWD" \
        /tmp/mlf/bin/python -I <this file> <this directory>

MLflow's own OTLP/HTTP protobuf exporter posts to a receiver on loopback, in
dual-export mode with a local SQLite tracking store. Each request body is written
as received. No model is called: the spans are written by hand. One process
records one mode, and the exporter flushes when that process exits.
"""

from __future__ import annotations

import http.server
import os
import subprocess
import sys
import threading
from importlib.metadata import version
from pathlib import Path
from typing import Any

PINNED = "3.19.0"
FILES = {"genai-semconv.pb": True, "mlflow-default.pb": False}


def _trace() -> None:
    """One trace: a chain holding a retriever, a chat model, a tool and an untyped span."""
    import mlflow  # type: ignore[import-not-found]
    from mlflow.entities import SpanType  # type: ignore[import-not-found]

    mlflow.set_experiment("synthetic-experiment")
    with mlflow.start_span("synthetic-chain", span_type=SpanType.CHAIN) as chain:
        chain.set_inputs({"question": "CANARY-QUESTION"})
        with mlflow.start_span("synthetic-retriever", span_type=SpanType.RETRIEVER) as found:
            found.set_outputs(["CANARY-DOCUMENT"])
        with mlflow.start_span("synthetic-chat", span_type=SpanType.CHAT_MODEL) as chat:
            chat.set_attribute("mlflow.llm.model", "synthetic-model")
            chat.set_attribute("mlflow.llm.provider", "synthetic-provider")
            chat.set_attribute("mlflow.chat.tokenUsage", {"input_tokens": 12, "output_tokens": 7})
            chat.set_attribute("mlflow.message.format", "openai")
            chat.set_inputs({"messages": [{"role": "user", "content": "CANARY-PROMPT"}]})
            message = {"role": "assistant", "content": "CANARY-RESPONSE"}
            chat.set_outputs(
                {"choices": [{"index": 0, "finish_reason": "stop", "message": message}]}
            )
        with mlflow.start_span("synthetic_tool", span_type=SpanType.TOOL) as tool:
            tool.set_inputs({"key": "CANARY-ARGUMENT"})
            tool.set_outputs("CANARY-RESULT")
        with mlflow.start_span("synthetic-step"):
            pass
    mlflow.flush_trace_async_logging()


def _record(out: Path, semconv: bool) -> None:
    bodies: list[bytes] = []

    class Receiver(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.getcwd(),
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{server.server_port}/v1/traces",
        "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
        "OTEL_BSP_SCHEDULE_DELAY": "60000",  # one batch, so one request holds the trace
        "MLFLOW_TRACE_ENABLE_OTLP_DUAL_EXPORT": "true",
        "MLFLOW_TRACKING_URI": f"sqlite:///{Path.cwd() / (out.stem + '.db')}",
        "MLFLOW_DISABLE_TELEMETRY": "true",
        "DO_NOT_TRACK": "true",
    }
    if semconv:
        env["MLFLOW_ENABLE_OTEL_GENAI_SEMCONV"] = "true"
    subprocess.run([sys.executable, "-I", __file__, "--trace"], env=env, check=True)
    server.shutdown()
    if len(bodies) != 1:
        raise SystemExit(f"expected one request, got {len(bodies)}")
    out.write_bytes(bodies[0])


def main() -> None:
    if version("mlflow") != PINNED:
        raise SystemExit(f"mlflow {PINNED} required")
    if sys.argv[1] == "--trace":
        _trace()
        return
    target = Path(sys.argv[1]).resolve()
    for name, semconv in FILES.items():
        _record(target / name, semconv)


if __name__ == "__main__":
    main()
