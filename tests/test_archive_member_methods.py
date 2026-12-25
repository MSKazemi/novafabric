"""Untrusted archives are read with the two compression methods that inflate in steps.

``zipfile`` in some supported Python releases inflates a bzip2 or LZMA member whole for one
sized read, so a few hundred bytes became the whole member in memory before any limit ran.
"""

from __future__ import annotations

import asyncio
import json
import logging
import zipfile
from pathlib import Path

import pytest

from novafabric.eval import inspect_eval_log, inspect_interop
from novafabric.eval.inspect_eval_log import import_eval_archive
from novafabric.eval.inspect_interop import InspectLogError, import_inspect_log
from novafabric.kg.consumer import CapsuleEventConsumer
from novafabric.server import ingest
from novafabric.server.config import IngestConfig
from novafabric.server.errors import BadRequestError
from novafabric.session.bundle import verify_session_bundle

METHODS = [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA]


def _zip(path: Path, name: str, data: bytes, method: int) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(name, data, method)
    return path


@pytest.fixture(autouse=True)
def _never_inflated(monkeypatch: pytest.MonkeyPatch) -> None:
    real = zipfile._get_decompressor  # type: ignore[attr-defined]

    def guarded(method: int) -> object:
        assert method not in METHODS, "a member that must be refused was opened"
        return real(method)

    monkeypatch.setattr(zipfile, "_get_decompressor", guarded)


@pytest.mark.parametrize("method", METHODS)
def test_a_server_upload_is_refused(tmp_path: Path, method: int) -> None:
    path = _zip(tmp_path / "a.zip", "capsule.yaml", b"run_id: r\n", method)
    out = tmp_path / "out"
    out.mkdir()
    with zipfile.ZipFile(path) as zf:
        with pytest.raises(BadRequestError, match="compression method"):
            ingest.read_member_guarded(zf, "capsule.yaml", IngestConfig())
        with pytest.raises(BadRequestError, match="compression method"):
            ingest.extract_archive(zf, out, IngestConfig())


@pytest.mark.parametrize("method", METHODS)
def test_a_session_bundle_is_refused(tmp_path: Path, method: int) -> None:
    report = verify_session_bundle(_zip(tmp_path / "s.zip", "session.json", b"{}", method))
    assert not report.ok
    assert "compression method" in report.problems[0]


def test_a_damaged_session_bundle_is_a_problem_not_an_exception(tmp_path: Path) -> None:
    path = _zip(tmp_path / "s.zip", "a", b"hello" * 50, zipfile.ZIP_DEFLATED)
    raw = bytearray(path.read_bytes())
    raw[31:36] = b"\xff" * 5
    path.write_bytes(raw)
    assert not verify_session_bundle(path).ok


@pytest.mark.parametrize("method", METHODS)
def test_an_eval_archive_is_refused(tmp_path: Path, method: int) -> None:
    path = _zip(tmp_path / "a.eval", "header.json", b"{}", method)
    with pytest.raises(InspectLogError, match="cannot read member header.json"):
        import_eval_archive(path, tmp_path / "capsule")


@pytest.mark.parametrize("method", METHODS)
def test_a_knowledge_graph_archive_is_skipped(
    tmp_path: Path, method: int, caplog: pytest.LogCaptureFixture
) -> None:
    store = tmp_path / "store"
    store.mkdir()
    _zip(store / "bad.zip", "tool-calls.jsonl", b'{"a": 1}\n', method)
    _zip(store / "good.zip", "tool-calls.jsonl", b'{"b": 1}\n', zipfile.ZIP_DEFLATED)

    async def read() -> list[dict[str, object]]:
        return [e async for e in CapsuleEventConsumer().iter_from_directory(store)]

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(read()) == [{"b": 1}]
    assert "bad.zip" in caplog.text


def _many_values() -> bytes:
    return b'{"version":2,"x":[' + b"[]," * 100 + b"[]]}"


def test_an_eval_member_of_too_many_values_is_refused_unparsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inspect_interop, "MAX_LOG_VALUES", 100)
    path = _zip(tmp_path / "a.eval", "header.json", _many_values(), zipfile.ZIP_DEFLATED)
    with pytest.raises(InspectLogError, match="more than 100 JSON values"):
        import_eval_archive(path, tmp_path / "capsule")


def test_an_eval_archive_is_bounded_over_all_its_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inspect_interop, "MAX_LOG_VALUES", 100)
    path = tmp_path / "a.eval"
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(10):
            body = {"id": i, "epoch": 1, "scores": {"s": list(range(20))}}
            zf.writestr(f"samples/{i}_epoch_1.json", json.dumps(body))
    with pytest.raises(InspectLogError, match="all samples together"):
        import_eval_archive(path, tmp_path / "capsule")


def test_a_json_log_of_too_many_values_is_refused_unparsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inspect_interop, "MAX_LOG_VALUES", 100)
    path = tmp_path / "log.json"
    path.write_bytes(_many_values())
    with pytest.raises(InspectLogError, match="more than 100 JSON values"):
        import_inspect_log(path)


def test_the_member_reader_of_eval_archives_still_reads_deflate(tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.eval", "other.json", b"[1]", zipfile.ZIP_DEFLATED)
    with path.open("rb") as raw, zipfile.ZipFile(raw) as zf:
        info = zf.getinfo("other.json")
        assert inspect_eval_log._read_member(zf, raw, info) == b"[1]"
