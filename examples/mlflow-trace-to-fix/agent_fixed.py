"""Synthetic refund agent after the fix: it refunds only what is still owed.

No model, network or real data. The one line it prints names the SHA-256 of this file,
because the capsule of a replay does not record which version of the code ran.
``sha256:`` in front matters: a bare 64-digit value is redacted as a possible key.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from novafabric.capture import record


@record.tool(mutation_class="read-only", version="1")
def read_order(order_id: str) -> dict[str, int]:
    """Return an invented order. A replay answers this from the recording."""
    return {"paid_cents": 4200, "refunded_cents": 4200}


def main() -> None:
    order = read_order("order-17")
    refund = order["paid_cents"] - order["refunded_cents"]
    code = "sha256:" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    print(json.dumps({"code": code, "output": {"refund_cents": refund}}))


if __name__ == "__main__":
    main()
