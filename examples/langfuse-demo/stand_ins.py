"""Two small HTTP servers on loopback: a model and a trace receiver. NEITHER IS LANGFUSE.

The receiver checks the path and the key and keeps what it was sent. It does not check,
store, merge, price or show a trace as Langfuse does, so a ``200`` from it says nothing
about how a real Langfuse would treat the request.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TRACES = "/api/public/otel/v1/traces"
TOKENS = (120, 30)


class _Handler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass  # request lines and headers can carry a key

    def read_body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def answer(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _Server:
    """A server that can be stopped and started again on the same port."""

    def __init__(self, handler: type[_Handler]) -> None:
        self._handler = handler
        self._port = 0
        self.start()

    def start(self) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", self._port), self._handler)
        self._port = self._server.server_port
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._port}"


class ModelStandIn(_Server):
    """An OpenAI-style chat endpoint; ``demo-broken-model`` answers 500."""

    def __init__(self, content: str) -> None:
        class Handler(_Handler):
            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                model = json.loads(self.read_body())["model"]
                if model == "demo-broken-model":
                    self.answer(500, {"error": {"message": f"made-up failure {content}"}})
                    return
                message = {"role": "assistant", "content": f"It was shipped. {content}"}
                self.answer(200, {
                    "id": "demo", "object": "chat.completion", "created": 0, "model": model,
                    "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                    "usage": {"prompt_tokens": TOKENS[0], "completion_tokens": TOKENS[1],
                              "total_tokens": sum(TOKENS)},
                })  # fmt: skip

        super().__init__(Handler)


class ReceiverStandIn(_Server):
    """Keeps every request it accepts, in order: ``bodies`` are the exact bytes."""

    def __init__(self, key: str) -> None:
        self.bodies: list[bytes] = []
        #: The next request is kept, then the connection closes without an answer.
        self.lose_next_answer = False
        receiver = self

        class Handler(_Handler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.read_body()
                if self.path != TRACES:
                    self.answer(404, {})
                elif self.headers.get("Authorization") != f"Bearer {key}":
                    self.answer(401, {})
                else:
                    receiver.bodies.append(body)
                    if receiver.lose_next_answer:
                        receiver.lose_next_answer = False
                        self.close_connection = True
                    else:
                        self.answer(200, {})

        super().__init__(Handler)

    def spans(self) -> list[dict[str, Any]]:
        """The spans of every request it kept, copies included."""
        return [
            span
            for body in self.bodies
            for resource in json.loads(body)["resourceSpans"]
            for scope in resource["scopeSpans"]
            for span in scope["spans"]
        ]
