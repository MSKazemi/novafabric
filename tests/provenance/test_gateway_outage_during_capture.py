"""An AI gateway that is down during a capture: the run goes on, and nothing is made up.

A real capture of a small program that calls the gateway through the ``openai`` SDK. The
gateway's port is reserved and nothing listens on it, so every connection is refused.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.provenance.gateway_receipt import (
    SCHEMA_VERSION,
    GatewayReceipt,
    compare_route,
    parse_gateway_receipt,
)

pytest.importorskip("openai")

CONFIGURED = {"route": "chat-default", "provider": "openai", "model": "gpt-4o-mini"}

#: ``argv``: gateway port, output file, ``handle`` or ``raise``.
WORKLOAD = """
import sys
from pathlib import Path
import openai

port, out, mode = sys.argv[1:]
client = openai.OpenAI(
    base_url=f"http://127.0.0.1:{port}/v1", api_key="unused", max_retries=0, timeout=10
)
try:
    client.chat.completions.create(
        model="gpt-4o-mini", messages=[{"role": "user", "content": "hello"}]
    )
except openai.APIConnectionError:
    if mode == "raise":
        raise
    Path(out).write_text("finished without the gateway")
"""


@pytest.fixture()
def closed_port() -> Iterator[int]:
    """A port that refuses connections: bound here, so nobody else can listen on it."""
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        yield reserved.getsockname()[1]


def _command(tmp_path: Path, port: int, mode: str, out: str) -> list[str]:
    script = tmp_path / "workload.py"
    script.write_text(WORKLOAD)
    return [sys.executable, str(script), str(port), str(tmp_path / out), mode]


def _calls(capsule: Path) -> list[dict[str, Any]]:
    lines = (capsule / "model-calls.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def _receipt(calls: list[dict[str, Any]]) -> GatewayReceipt:
    """The receipt of a route, with an observation for every model a response named.

    A call that got no answer is left out: the record schema requires a response model, so
    its record repeats the requested one (``docs/gateway-receipts.md``).
    """
    served = [c["gen_ai.response.model"] for c in calls if c["status"] != "error"]
    return parse_gateway_receipt({
        "schema_version": SCHEMA_VERSION,
        "configured": CONFIGURED,
        "observations": [{"source": "gateway_response", "model": model} for model in served],
    })


def test_a_run_that_handles_the_outage_finishes_and_the_route_is_not_observed(
    tmp_path: Path, closed_port: int
) -> None:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=_command(tmp_path, closed_port, "handle", "captured.txt")
    )

    assert result.exit_code == 0
    assert (tmp_path / "captured.txt").read_text() == "finished without the gateway"
    calls = _calls(result.capsule_dir)
    assert calls, "the failed call must be in the capsule"
    assert {call["status"] for call in calls} == {"error"}

    receipt = _receipt(calls)
    assert (receipt.observations, receipt.usage, receipt.cost, receipt.latency) == ((),) * 4
    comparison = compare_route(receipt)
    assert (comparison.provider.status, comparison.model.status) == ("unobserved",) * 2
    # What was configured is still shown as configured, never as reported.
    assert (comparison.model.configured, comparison.model.observed) == ("gpt-4o-mini", ())


def test_a_run_that_fails_on_the_outage_fails_as_it_does_without_capture(
    tmp_path: Path, closed_port: int
) -> None:
    command = _command(tmp_path, closed_port, "raise", "never.txt")
    plain = subprocess.run(  # noqa: S603
        command, env=dict(os.environ), capture_output=True, timeout=60, check=False
    )

    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=command)

    assert plain.returncode != 0
    assert result.exit_code == plain.returncode
    manifest = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())
    assert manifest["status"] == "failure"
    assert compare_route(_receipt(_calls(result.capsule_dir))).model.status == "unobserved"
