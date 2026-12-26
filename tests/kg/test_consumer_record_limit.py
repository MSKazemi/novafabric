"""The records of one capsule ZIP member are bounded, not only the length of each.

The reader keeps something for every record of ``model-calls.jsonl``, and a repeated line
compresses to almost nothing, so a small file could hold many millions of them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import zipfile
from pathlib import Path

import pytest

from novafabric.kg.consumer import CapsuleEventConsumer

#: Lines of one member that are always read, however small the archive.
FLOOR = 100_000
EVENT = '{"agent_id":"a"}\n'
MEMBERS = ["model-calls.jsonl", "tool-calls.jsonl"]


def _capsule_zip(directory: Path, members: dict[str, str]) -> Path:
    path = directory / "capsule.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return path


def _agents(directory: Path) -> list[str]:
    async def collect() -> list[str]:
        events = CapsuleEventConsumer().iter_from_directory(directory)
        return [event["agent_id"] async for event in events]

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(collect())
    finally:
        loop.close()


@pytest.mark.parametrize("line", [EVENT, "\n"], ids=["records", "blank-lines"])
@pytest.mark.parametrize("member", MEMBERS)
def test_a_small_archive_with_too_many_lines_in_a_member_has_it_left_out(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, member: str, line: str
) -> None:
    [other] = [name for name in MEMBERS if name != member]
    path = _capsule_zip(tmp_path, {member: line * (FLOOR + 1), other: '{"agent_id":"kept"}\n'})

    with caplog.at_level(logging.WARNING, logger="novafabric.kg.consumer"):
        assert _agents(tmp_path) == ["kept"]

    [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert f"{path}/{member}" in warning
    assert f"more than {FLOOR} lines" in warning


@pytest.mark.parametrize("member", MEMBERS)
def test_a_member_at_the_limit_is_read(tmp_path: Path, member: str) -> None:
    _capsule_zip(tmp_path, {member: EVENT * FLOOR})

    assert len(_agents(tmp_path)) == FLOOR


def test_the_limit_grows_with_the_archive(tmp_path: Path) -> None:
    """Records that differ, as real ones do, take room in the archive: all are read."""
    ids = random.Random(0)
    text = "".join(
        json.dumps({"agent_id": "a", "model_call_id": f"{ids.getrandbits(128):032x}"}) + "\n"
        for _ in range(FLOOR + 1)
    )
    _capsule_zip(tmp_path, {"model-calls.jsonl": text})

    assert len(_agents(tmp_path)) == FLOOR + 1
