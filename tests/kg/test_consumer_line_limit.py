"""A line of a capsule ZIP member over the record limit is skipped, not held."""
from __future__ import annotations

import asyncio
import json
import logging
import zipfile
from pathlib import Path

import pytest

from novafabric.kg.consumer import CapsuleEventConsumer

LIMIT = 16 * 1024 * 1024


@pytest.mark.parametrize("member", ["model-calls.jsonl", "tool-calls.jsonl"])
def test_a_line_over_the_limit_is_skipped_and_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, member: str
) -> None:
    records = [{"agent_id": name} for name in ("before", "large", "after")]
    records[1]["padding"] = "x" * LIMIT
    with zipfile.ZipFile(tmp_path / "capsule.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member, "".join(json.dumps(r) + "\n" for r in records))

    async def collect() -> list[str]:
        events = CapsuleEventConsumer().iter_from_directory(tmp_path)
        return [event["agent_id"] async for event in events]

    loop = asyncio.new_event_loop()
    try:
        with caplog.at_level(logging.WARNING, logger="novafabric.kg.consumer"):
            assert loop.run_until_complete(collect()) == ["before", "after"]
    finally:
        loop.close()
    [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert f"line 2 of {tmp_path / 'capsule.zip'}/{member}" in warning
    assert f"longer than {LIMIT} bytes" in warning
