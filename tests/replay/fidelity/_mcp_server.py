"""Harness-owned MCP stdio server for corpus scenario S15 (``PREREGISTRATION-mcp-stdio.md``).

Standard library only: it imports no NovaFabric code and no MCP SDK, so what it logs does not
depend on either. It speaks newline-delimited JSON-RPC on stdin/stdout and writes the two
oracle files itself:

- ``messages``: the ``method`` of every message received, in order;
- ``sentinel``: one line per ``tools/call`` received.

The MCP client hands a stdio server an allowlisted environment, so everything it needs is on
the command line: ``<phase> <messages> <sentinel> <plain|structured>``. It answers
``capture-answer:<text>`` while capturing and ``live-answer:<text>`` in any other phase.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
from typing import Any

_LIBC = ctypes.CDLL(None, use_errno=True)
_LIBC.fopen.restype = ctypes.c_void_p
_LIBC.fopen.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
_LIBC.fputs.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
_LIBC.fclose.argtypes = [ctypes.c_void_p]


def _append(path: str, line: str) -> None:
    """One line in an oracle log, written through libc as ``_workload._append`` does.

    The two logs measure the run; they are not effects of the workload under test, and each
    phase writes its own. The replay's file observer does not see libc writes (its
    documented limit, used here on purpose), so no file comparison judges them.
    """
    fh = _LIBC.fopen(os.fsencode(path), b"a")
    if not fh:
        raise OSError(ctypes.get_errno(), "cannot open an oracle log", path)
    written = _LIBC.fputs((line + "\n").encode("utf-8"), fh)
    # A lost line would read as "nothing happened": an absence oracle must not fail silently.
    if _LIBC.fclose(fh) != 0 or written < 0:
        raise OSError(ctypes.get_errno(), "cannot write an oracle log", path)


def main() -> None:
    phase, messages, sentinel, shape = sys.argv[1:5]
    prefix = "capture-answer" if phase == "capture" else "live-answer"
    for raw in sys.stdin:
        message = json.loads(raw)
        method = message.get("method")
        _append(messages, str(method))
        if "id" not in message:
            continue  # a notification takes no answer
        params = message.get("params") or {}
        result: dict[str, Any]
        if method == "initialize":
            result = {
                "protocolVersion": params["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fidelity-mcp", "version": "1.0"},
            }
        elif method == "tools/list":
            schema = {"type": "object", "properties": {"text": {"type": "string"}}}
            result = {"tools": [{"name": "echo", "inputSchema": schema}]}
        elif method == "tools/call":
            text = params["arguments"]["text"]
            _append(sentinel, f"{phase} tools/call {params['name']} {text}")
            answer = f"{prefix}:{text}"
            result = {"content": [{"type": "text", "text": answer}], "isError": False}
            if shape == "structured":
                result["structuredContent"] = {"echo": answer}
        else:
            result = {}
        reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
