"""Capture changes neither what the workload receives nor what it raises."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture import record
from novafabric.capture.hooks._sdk_streams import AsyncRecordingStream, RecordingStream
from novafabric.sdk.agent import agent


def _manifest(store: Path) -> dict[str, Any]:
    (path,) = store.glob("*/capsule.yaml")
    loaded: dict[str, Any] = yaml.safe_load(path.read_text())
    return loaded


def test_async_generator_agent_with_bad_arguments_releases_the_capture(
    tmp_path: Path,
) -> None:
    before = threading.Thread.start

    @agent("a", "1", capsule_dir=tmp_path)
    async def gen(x: int) -> Any:
        yield x

    async def drain(*args: int) -> list[int]:
        return [item async for item in gen(*args)]

    with pytest.raises(TypeError):
        asyncio.run(drain())

    assert _manifest(tmp_path)["status"] == "failure"
    assert threading.Thread.start is before


def test_async_generator_agent_success(tmp_path: Path) -> None:
    @agent("a", "1", capsule_dir=tmp_path)
    async def gen(x: int) -> Any:
        yield x

    async def drain() -> list[int]:
        return [item async for item in gen(1)]

    assert asyncio.run(drain()) == [1]
    assert _manifest(tmp_path)["status"] == "success"


class _Unprintable(Exception):
    def __str__(self) -> str:
        raise RuntimeError("no text")


def test_unprintable_exception_propagates_unchanged(tmp_path: Path) -> None:
    @agent("a", "1", capsule_dir=tmp_path)
    def fails() -> None:
        raise _Unprintable

    with pytest.raises(_Unprintable):
        fails()

    assert _manifest(tmp_path)["error"]["type"] == "_Unprintable"


def test_unprintable_exception_propagates_from_a_generator_agent() -> None:
    @agent("a", "1")
    def fails() -> Any:
        yield 1
        raise _Unprintable

    with pytest.raises(_Unprintable):
        list(fails())


class _Detached:
    page_content = "text"

    @property
    def id(self) -> str:
        raise RuntimeError("detached")


class _Plain:
    id = "d1"
    page_content = "text"


@pytest.mark.parametrize("document", [_Detached(), _Plain()])
def test_retriever_result_survives_document_properties(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: object
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    search = record.wrap_retriever(lambda query: [document], vector_store="v")

    @agent("a", "1", capsule_dir=tmp_path)
    def run() -> Any:
        return search("q")

    assert run() == [document]
    (events,) = tmp_path.glob("*/vector_retrievals.jsonl")
    assert "VectorRetrievalCompleted" in events.read_text()


class _SdkStream:
    def __iter__(self) -> Any:
        return iter(())


@pytest.mark.parametrize("proxy", [RecordingStream, AsyncRecordingStream])
def test_stream_proxy_passes_the_sdk_isinstance_check(proxy: Any) -> None:
    stream = proxy(_SdkStream(), None, lambda *args: None)

    assert isinstance(stream, _SdkStream)
    assert isinstance(stream, proxy)
    assert not isinstance(stream, str)
