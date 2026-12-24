"""One scripted MCP tool call through ``nova mcp-proxy``. No language model is involved.

Run it under ``nova capture`` (``run.py`` does):  python agent.py CONFIG.json
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SERVER = Path(__file__).resolve().parent / "mcp_server.py"


def main(config_file: str) -> int:
    config = json.loads(Path(config_file).read_text(encoding="utf-8"))
    nova = [sys.executable, "-m", "novafabric.cli.main", "mcp-proxy", "--"]
    proxy = subprocess.Popen(
        [*nova, sys.executable, str(SERVER), config_file],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    stdin, stdout = proxy.stdin, proxy.stdout
    assert stdin is not None and stdout is not None

    def call(rpc_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        message = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}
        stdin.write(json.dumps(message) + "\n")
        stdin.flush()
        result: dict[str, Any] = json.loads(stdout.readline())["result"]
        return result

    call(
        1,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "two-tenant-agent", "version": "0.1.0"},
        },
    )
    result = call(
        2,
        "tools/call",
        {
            "name": "configmaps_list",
            "arguments": {"namespace": config["namespace"]},
            "_meta": {"traceparent": config["traceparent"]},
        },
    )
    print(result["content"][0]["text"])
    stdin.close()
    return proxy.wait(timeout=60)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
