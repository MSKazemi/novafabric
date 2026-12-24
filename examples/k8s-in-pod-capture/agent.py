"""The workload of the example Job: one model call and one MCP tool call, both to stand-ins.

It prints that it is done and nothing else: what it asked and what came back is for the
capsule, not for the pod's log. It also writes down which rights it has (``FACTS_FILE``), so
the check can say that the capture worked without more.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from openai import OpenAI

TOKEN = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")


def _write_error(path: str) -> str:
    """The name of the error that writing *path* gives, or ``none``."""
    try:
        with open(path, "x"):
            pass
    except OSError as exc:
        return errno.errorcode.get(exc.errno or 0, "unknown")
    os.unlink(path)
    return "none"


def rights() -> dict[str, Any]:
    status = Path("/proc/self/status").read_text(encoding="utf-8")
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    return {
        "uid": os.getuid(),
        "write_to_root": _write_error("/nova-write-test"),
        "service_account_token": TOKEN.exists(),
        "capabilities": int(fields["CapEff"].strip(), 16),
        "no_new_privileges": fields["NoNewPrivs"].strip() == "1",
    }


def ask_the_model() -> None:
    client = OpenAI(
        base_url=f"http://{os.environ['MODEL_HOST']}:{os.environ['MODEL_PORT']}/v1",
        api_key=Path(os.environ["MODEL_KEY_FILE"]).read_text(encoding="utf-8").strip(),
        max_retries=0,
        timeout=60,
    )
    client.chat.completions.create(
        model="stand-in-model",
        messages=[{"role": "user", "content": "Where is my parcel? PRIVATE-PROMPT"}],
    )


async def call_the_tool() -> None:
    async with streamable_http_client(os.environ["TOOLS_URL"]) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("find_parcel", {"parcel": "PRIVATE-ARGUMENT"})
            if result.isError:
                raise RuntimeError("the tool call failed")


def main() -> None:
    Path(os.environ["FACTS_FILE"]).write_text(json.dumps(rights()) + "\n", encoding="utf-8")
    ask_the_model()
    asyncio.run(call_the_tool())
    print("agent done")


if __name__ == "__main__":
    main()
