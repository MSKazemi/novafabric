"""Synthetic support agent: one model call and one recorded tool call.

``agent.py fail`` adds a model call that the server answers with an error and a tool
call that raises, and exits 3. ``DEMO_MODEL_URL`` is a stand-in model on this machine;
no key is used.
"""

from __future__ import annotations

import os
import sys

import httpx

from novafabric.capture import record


@record.tool(mutation_class="read-only", version="1")
def look_up_order(order: str) -> dict[str, str]:
    """Return an invented order."""
    return {"status": f"shipped {os.environ['DEMO_CONTENT']}"}


@record.tool(mutation_class="read-only", version="1")
def look_up_refund(order: str) -> dict[str, str]:
    raise PermissionError(f"refused: {order}")


def ask(client: httpx.Client, model: str) -> int:
    question = f"Where is my order? {os.environ['DEMO_CONTENT']}"
    return client.post(
        os.environ["DEMO_MODEL_URL"],
        json={"model": model, "messages": [{"role": "user", "content": question}]},
    ).status_code


def main(mode: str) -> int:
    order = f"order-1 {os.environ['DEMO_CONTENT']}"
    # trust_env: a proxy variable must not take the call off this machine.
    with httpx.Client(trust_env=False, timeout=30) as client:
        if ask(client, "demo-model") != 200:
            return 1
        look_up_order(order)
        if mode == "ok":
            return 0
        ask(client, "demo-broken-model")
        try:
            look_up_refund(order)
        except PermissionError:
            pass
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
