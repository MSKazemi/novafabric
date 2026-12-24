"""Runs in NovaFabric's environment for ``check.py`` and prints JSON.

``send.py describe CAPSULE`` prints the request the exporter would send and its
SHA-256. ``send.py send ENDPOINT RECEIPT_DIR CAPSULE`` sends it through the queue,
with the headers that ``docs/integrations/langfuse.md`` documents.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Callable

from novafabric.interop.otlp_delivery import ExportQueue
from novafabric.interop.otlp_export import build_trace_request


def describe(capsule: str) -> dict[str, object]:
    request = build_trace_request(capsule)
    body = json.dumps(request, separators=(",", ":")).encode()
    return {"request": request, "sha256": hashlib.sha256(body).hexdigest()}


def send(endpoint: str, receipt_dir: str, capsule: str) -> dict[str, object]:
    queue = ExportQueue(
        endpoint,
        allowed_hosts=["127.0.0.1"],
        receipt_dir=receipt_dir,
        headers={
            "Authorization": f"Bearer {os.environ['LANGFUSE_SECRET_KEY']}",
            "langfuse-project-id": os.environ["LANGFUSE_PROJECT_ID"],
            "x-langfuse-ingestion-version": "4",
        },
        timeout_s=30,
    )
    queue.submit(capsule)
    (result,) = queue.drain()
    return {
        "status": result.status,
        "attempts": result.attempts,
        "possibly_delivered": result.possibly_delivered,
        "receipt": str(result.receipt_path),
        "error": result.error,
    }


if __name__ == "__main__":
    actions: dict[str, Callable[..., dict[str, object]]] = {"describe": describe, "send": send}
    print(json.dumps(actions[sys.argv[1]](*sys.argv[2:])))
