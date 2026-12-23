"""SIMULATED agent: one scripted, read-only investigation through ``nova mcp-proxy``.

No language model is involved. Run it under ``nova capture`` (``run.py`` does).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REQUEST = "SIMULATED: why is the checkout service in namespace demo-shop unavailable?"
#: Fixed, so the fixture audit log and trace can name it.
TRACEPARENT = "00-5a1ab1e0000000000000000000000001-c11e000000000001-01"


def main() -> int:
    proxy = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "novafabric.cli.main",
            "mcp-proxy",
            "--",
            sys.executable,
            str(HERE / "simulated_cluster.py"),
        ],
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
        answer: dict[str, Any] = json.loads(stdout.readline())
        result: dict[str, Any] = answer["result"]
        return result

    print(REQUEST)
    call(
        1,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "simulated-agent", "version": "0.1.0"},
        },
    )
    result = call(
        2,
        "tools/call",
        {
            "name": "pods_list",
            "arguments": {"namespace": "demo-shop"},
            "_meta": {"traceparent": TRACEPARENT},
        },
    )
    for pod in json.loads(result["content"][0]["text"])["pods"]:
        print(f"SIMULATED finding: {pod['name']} is {pod['phase']} ({pod['reason']})")
    stdin.close()
    return proxy.wait(timeout=60)


if __name__ == "__main__":
    sys.exit(main())
