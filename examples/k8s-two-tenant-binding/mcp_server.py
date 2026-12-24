"""A small MCP server (stdio) with one read-only tool: the ConfigMap names of a namespace.

It asks a Kubernetes API server with a bearer token, and writes the trace NovaFabric needs:
a span for the tool call below the caller's ``traceparent``, and below that a span for the API
request with the ``Audit-ID`` the API server answered. It is written for this example and is
not a vendor's MCP server.

    python mcp_server.py CONFIG.json
"""

from __future__ import annotations

import json
import secrets
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

TOOL = {
    "name": "configmaps_list",
    "description": "List the names of the ConfigMaps in one namespace (read-only).",
    "inputSchema": {
        "type": "object",
        "properties": {"namespace": {"type": "string"}},
        "required": ["namespace"],
    },
    "annotations": {"readOnlyHint": True},
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the bearer token to wherever the answer points."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None  # the redirect itself is then the answer, as an HTTPError


def list_configmaps(
    config: dict[str, Any], namespace: str, audit_id: str | None = None
) -> tuple[int, list[str], str]:
    """``(status, names, audit ID)`` of one API request. *audit_id* asks for that ID."""
    path = f"/api/v1/namespaces/{urllib.parse.quote(namespace, safe='')}/configmaps"
    token = Path(config["token_file"]).read_text(encoding="utf-8").strip()
    request = urllib.request.Request(
        config["api_server"] + path, headers={"Authorization": f"Bearer {token}"}
    )
    if audit_id:
        request.add_header("Audit-ID", audit_id)
    handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({}), _NoRedirect()]
    if config.get("ca_file"):
        context = ssl.create_default_context(cafile=config["ca_file"])
        handlers.append(urllib.request.HTTPSHandler(context=context))
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=30) as answer:
            items = json.load(answer)["items"]
            names = [item["metadata"]["name"] for item in items]
            return answer.status, names, answer.headers["Audit-ID"]
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, [], exc.headers["Audit-ID"]


def _span(trace: str, span: str, parent: str, name: str, **attributes: Any) -> dict[str, Any]:
    return {
        "traceId": trace,
        "spanId": span,
        "parentSpanId": parent,
        "name": name,
        "attributes": [{"key": key, "value": value} for key, value in attributes.items()],
    }


def _call(config: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    _, trace, caller, _ = params["_meta"]["traceparent"].split("-")
    status, names, audit_id = list_configmaps(config, params["arguments"]["namespace"])
    tool, api = secrets.token_hex(8), secrets.token_hex(8)
    spans = [
        _span(trace, tool, caller, f"tools/call {TOOL['name']}"),
        _span(
            trace, api, tool, "GET",
            **{"http.response.header.audit-id": {
                "arrayValue": {"values": [{"stringValue": audit_id}]}}},
        ),
    ]  # fmt: skip
    Path(config["trace_file"]).write_text(
        json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}), encoding="utf-8"
    )
    text = json.dumps({"status": status, "configmaps": names})
    return {"content": [{"type": "text", "text": text}], "isError": status != 200}


def main(config_file: str) -> None:
    config = json.loads(Path(config_file).read_text(encoding="utf-8"))
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        method, params = message.get("method"), message.get("params") or {}
        answer: dict[str, Any]
        if method == "initialize":
            answer = {
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "two-tenant-example", "version": "0.1.0"},
                }
            }
        elif method == "tools/list":
            answer = {"result": {"tools": [TOOL]}}
        elif method == "tools/call" and params.get("name") == TOOL["name"]:
            answer = {"result": _call(config, params)}
        else:
            answer = {"error": {"code": -32601, "message": "not available"}}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], **answer}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv[1])
