"""The event files of one capsule ZIP are bounded together, by their unpacked size."""
from __future__ import annotations

import asyncio
import json
import logging
import zipfile
from pathlib import Path

import pytest

from novafabric.kg import consumer
from novafabric.kg.consumer import CapsuleEventConsumer


def _capsule(path: Path, **members: list[str]) -> int:
    """A deflated capsule ZIP of *members* (name stem to agent ids); its unpacked size."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for stem, agents in members.items():
            lines = "".join(json.dumps({"agent_id": a}) + "\n" for a in agents)
            zf.writestr(f"{stem.replace('_', '-')}.jsonl", lines)
        return sum(info.file_size for info in zf.infolist())


def _agents(root: Path) -> list[str]:
    async def collect() -> list[str]:
        events = CapsuleEventConsumer().iter_from_directory(root)
        return [event["agent_id"] async for event in events]

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(collect())
    finally:
        loop.close()


def test_a_capsule_over_the_total_is_left_out_whole_and_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    total = _capsule(tmp_path / "a.zip", model_calls=["m"] * 20, tool_calls=["t"] * 20)
    _capsule(tmp_path / "b.zip", tool_calls=["next"])
    # Each file of a.zip is under the limit: it is the two together that are over.
    monkeypatch.setattr(consumer, "MAX_ZIP_EVENT_BYTES", total - 1)

    with caplog.at_level(logging.WARNING, logger="novafabric.kg.consumer"):
        assert _agents(tmp_path) == ["next"]

    [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert str(tmp_path / "a.zip") in warning
    assert f"{total} bytes" in warning
    assert f"limit of {total - 1}" in warning
    assert "nothing of it is read" in warning


def test_a_capsule_at_the_total_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    total = _capsule(tmp_path / "a.zip", model_calls=["m"], tool_calls=["t"])
    monkeypatch.setattr(consumer, "MAX_ZIP_EVENT_BYTES", total)

    assert _agents(tmp_path) == ["m", "t"]
