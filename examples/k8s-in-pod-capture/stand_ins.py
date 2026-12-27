"""The two services the Jobs call: a model and an MCP server. Both only pretend.

    python stand_ins.py model      # one OpenAI-style chat endpoint, port MODEL_PORT
    python stand_ins.py tools      # one MCP tool over streamable HTTP, port TOOLS_PORT

Each prints one line per call it answered, never what was asked or answered. That count does
not come from NovaFabric, so the check can compare a capsule with what really happened.
"""

from __future__ import annotations

import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVED_MODEL = "served a model call"
SERVED_TOOL = "served a tool call"


class _Model(BaseHTTPRequestHandler):
    timeout = 60
    key = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass  # request lines are not ours to print

    def _answer(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        request = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        given = self.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {self.key}".encode()):
            self._answer(401, {"error": {"message": "wrong key"}})
            return
        if self.path != "/v1/chat/completions":
            self._answer(404, {"error": {"message": "no such path"}})
            return
        message = {"role": "assistant", "content": "It is on its way. PRIVATE-ANSWER"}
        # Counted before the answer: the caller may exit, and this server be stopped, right after.
        print(SERVED_MODEL, flush=True)
        self._answer(200, {
            "id": "chatcmpl-stand-in",
            "object": "chat.completion",
            "created": 0,
            "model": json.loads(request)["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
        })


def serve_model() -> None:
    _Model.key = Path(os.environ["MODEL_KEY_FILE"]).read_text(encoding="utf-8").strip()
    ThreadingHTTPServer(("", int(os.environ["MODEL_PORT"])), _Model).serve_forever()


def serve_tools() -> None:
    from mcp.server.fastmcp import FastMCP

    server = FastMCP(
        "stand-in-tools", host="0.0.0.0", port=int(os.environ["TOOLS_PORT"]),  # noqa: S104
        log_level="WARNING", stateless_http=True, json_response=True,
    )

    @server.tool()
    def find_parcel(parcel: str) -> str:
        """Where a parcel is (made up)."""
        print(SERVED_TOOL, flush=True)
        return "in the depot PRIVATE-RESULT"

    server.run(transport="streamable-http")


if __name__ == "__main__":
    {"model": serve_model, "tools": serve_tools}[sys.argv[1]]()
