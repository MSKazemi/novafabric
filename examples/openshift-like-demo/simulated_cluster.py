"""SIMULATED read-only cluster inspection MCP server (stdio). No cluster, no network.

It answers from ``fixtures/cluster.json`` and offers no tool that changes anything.
It is not OpenShift, Kubernetes or any vendor's MCP server.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

CLUSTER = Path(__file__).resolve().parent / "fixtures" / "cluster.json"
TOOL = {
    "name": "pods_list",
    "description": "SIMULATED: list the pods of one namespace from a fixed file (read-only).",
    "inputSchema": {
        "type": "object",
        "properties": {"namespace": {"type": "string"}},
        "required": ["namespace"],
    },
    "annotations": {"readOnlyHint": True},
}


def _answer(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        return {
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "simulated-openshift-like-cluster", "version": "0.1.0"},
            }
        }
    if method == "tools/list":
        return {"result": {"tools": [TOOL]}}
    if method == "tools/call" and params.get("name") == TOOL["name"]:
        cluster = json.loads(CLUSTER.read_text(encoding="utf-8"))
        namespace = params.get("arguments", {}).get("namespace")
        if namespace in cluster["namespaces"]:
            found = {"label": cluster["label"], "pods": cluster["namespaces"][namespace]}
            return {"result": {"content": [{"type": "text", "text": json.dumps(found)}]}}
    return {"error": {"code": -32602, "message": "SIMULATED: not available"}}


def main() -> None:
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        answer = _answer(message.get("method", ""), message.get("params") or {})
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], **answer}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
