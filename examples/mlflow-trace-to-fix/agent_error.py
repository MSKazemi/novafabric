"""Synthetic refund agent with a bug: it pays the customer although the lookup failed.

No model, network or real data. The one line it prints names the SHA-256 of this file,
because the capsule of a replay does not record which version of the code ran.
``sha256:`` in front matters: a bare 64-digit value is redacted as a possible key.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from novafabric.capture import record

REQUESTED_CENTS = 4200


@record.tool(mutation_class="read-only", version="1")
def read_order(order_id: str) -> dict[str, int]:
    """Know no such order. A replay raises the recorded error, not this one."""
    raise ValueError("order not found")


def main() -> None:
    try:
        order = read_order("order-99")
        refund = order["paid_cents"] - order["refunded_cents"]
    except ValueError:
        refund = REQUESTED_CENTS
    code = "sha256:" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    print(json.dumps({"code": code, "output": {"refund_cents": refund}}))


if __name__ == "__main__":
    main()
