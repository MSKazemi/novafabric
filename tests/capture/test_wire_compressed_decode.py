"""A streamed generic-wire reply sent as ``br`` or ``zstd`` is recorded.

An SDK method no SDK hook wraps (``anthropic``'s ``beta.messages.create``) is recorded
by the wire hook. The SDK sends with ``stream=True`` and reads afterwards, and the
provider answers ``br``, so the record held the request only: no body and no usage.
The bytes are now decoded with the client library's own decoder, into a second copy:
what the workload reads is unchanged.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks import _wire_body, install_all, uninstall_all
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._wire_body import WIRE_RESPONSE_EXT

URL = "https://api.anthropic.com/v1/messages?beta=true"
BODY = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-x",
    "content": [{"type": "text", "text": "hi " * 200}], "stop_reason": "end_turn",
    "usage": {"input_tokens": 11, "output_tokens": 7,
              "cache_read_input_tokens": 3, "cache_creation_input_tokens": 2},
}
RAW = json.dumps(BODY).encode()


def _compress(encoding: str, data: bytes) -> bytes:
    if encoding == "br":
        return bytes(pytest.importorskip("brotli").compress(data))
    zstandard = pytest.importorskip("zstandard")
    return bytes(zstandard.ZstdCompressor().compress(data))


@pytest.fixture(autouse=True)
def _clean_hooks() -> Iterator[None]:
    uninstall_all()
    yield
    uninstall_all()


@pytest.fixture
def capsule(tmp_path: Path) -> Iterator[Path]:
    writer = CapsuleWriter("run-wire-compressed", tmp_path)
    writer.open()
    token = install_all(writer, "0" * 16)
    try:
        yield writer.capsule_dir
    finally:
        uninstall_all(token)


def _record(capsule: Path) -> dict[str, Any]:
    (line,) = (capsule / "model-calls.jsonl").read_text().splitlines()
    record: dict[str, Any] = json.loads(line)
    return record


def _exchange(module: str, encoding: str, data: bytes) -> bytes:
    """Send like the SDK does (``stream=True``, then read); returns what was read."""
    lib = pytest.importorskip(module)

    class _Chunks(lib.SyncByteStream):  # type: ignore[misc, name-defined]
        def __iter__(self) -> Iterator[bytes]:
            for at in range(0, len(data), 7):
                yield data[at : at + 7]

    def handler(request: Any) -> Any:
        return lib.Response(200, headers={"content-encoding": encoding}, stream=_Chunks())

    with lib.Client(transport=lib.MockTransport(handler)) as client:
        request = client.build_request("POST", URL, json={"model": "m", "messages": []})
        response = client.send(request, stream=True)
        return bytes(response.read())


@pytest.mark.parametrize("module", ["httpx", "httpx2"])
@pytest.mark.parametrize("encoding", ["br", "zstd"])
def test_a_compressed_streamed_reply_is_recorded(
    capsule: Path, module: str, encoding: str,
) -> None:
    importlib.import_module("novafabric.capture.hooks._httpx")
    read = _exchange(module, encoding, _compress(encoding, RAW))

    assert read == RAW  # the workload's bytes are its own
    record = _record(capsule)
    assert RESPONSE_NOT_RECORDED_EXT not in record["extensions"]
    assert "".join(record["extensions"][WIRE_RESPONSE_EXT]["chunks"]).encode() == RAW
    assert record["gen_ai.usage.input_tokens"] == 11
    assert record["gen_ai.usage.output_tokens"] == 7
    assert record["nova.usage"]["cached_tokens"] == 3
    assert record["gen_ai.response.model"] == "claude-x"


@pytest.mark.parametrize("encoding", ["br", "zstd"])
def test_a_compressed_body_that_ends_early_is_not_recorded(
    capsule: Path, encoding: str,
) -> None:
    packed = _compress(encoding, RAW)
    try:
        _exchange("httpx", encoding, packed[: len(packed) // 2])
    except Exception:  # noqa: BLE001 -- the client itself may reject the short body
        pass
    ext = _record(capsule)["extensions"]
    assert WIRE_RESPONSE_EXT not in ext
    assert ext[RESPONSE_NOT_RECORDED_EXT]


@pytest.mark.parametrize("encoding", ["br", "zstd"])
def test_a_compressed_body_past_the_cap_is_dropped(
    capsule: Path, encoding: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_wire_body, "MAX_WIRE_BODY_CHARS", 100)
    assert _exchange("httpx", encoding, _compress(encoding, RAW)) == RAW
    ext = _record(capsule)["extensions"]
    assert "-character cap" in ext[RESPONSE_NOT_RECORDED_EXT]
