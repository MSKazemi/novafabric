"""The limits on ``GET /api/runs/{run_id}`` and its paged reads (ADR-0339).

A shared server holds one run's record files to the same limits as a
comparison. A paged request reads the run line by line and keeps only the page.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric import _bounded_yaml
from novafabric.capture.record_roles import (
    LOGICAL_CALL_ID_EXT,
    RECORD_ROLE_EXT,
    classify_model_calls,
    role_projection,
)
from novafabric.diff._engine import ComparisonTooLargeError, ReadLimits
from novafabric.diff._shape import YAML_VALUE_WEIGHT, scan_json_line, scan_yaml
from novafabric.serve import app as serve_app
from novafabric.serve import capsule_loader, diff_limits, run_detail_read
from novafabric.serve.app import create_app

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
URL = "/api/runs/run-a"
FILES = (
    "trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl", "lineage.jsonl", "assets.jsonl",
)
LISTS = (
    "trace", "model_calls", "transport_model_calls", "tool_calls", "lineage", "assets",
)
MANIFEST = "run_id: run-a\n"


@pytest.fixture(autouse=True)
def _no_limit_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CALLS", "BYTES", "VALUES", "DEPTH", "MANIFEST_BYTES"):
        monkeypatch.delenv(f"NOVA_SERVE_MAX_DIFF_{name}", raising=False)
    monkeypatch.delenv("NOVA_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("NOVA_OIDC_CLIENT_ID", raising=False)


def _lines(records: list[Any], end: str = "\n") -> str:
    return "".join(json.dumps(r) + end for r in records)


def _model(i: int, **extra: Any) -> dict[str, Any]:
    return {
        "model_call_id": f"mc-{i}",
        "gen_ai.request.messages": [{"role": "user", "content": f"question {i}"}],
        "gen_ai.response.choices": [{"message": {"content": "answer"}}],
        **extra,
    }


def _capsule(runs: Path, files: dict[str, str] | None = None) -> Path:
    cap = runs / "run-a"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(MANIFEST)
    for name, text in (files or {}).items():
        (cap / name).write_bytes(text.encode())
    return cap


def _small_files() -> dict[str, str]:
    return {
        "trace.jsonl": _lines([{"event": i} for i in range(4)]),
        "model-calls.jsonl": _lines([_model(i) for i in range(3)]),
        "tool-calls.jsonl": _lines([{"tool_call_id": f"tc-{i}"} for i in range(2)]),
        "lineage.jsonl": _lines([{"edge": 1}]),
        "assets.jsonl": _lines([{"asset": 1}]),
    }


def _client(runs: Path, *, shared: bool = True, **limits: int) -> TestClient:
    app = create_app(
        token=TOKEN, capsule_dir=runs, loopback_bind=not shared, **limits
    )
    return TestClient(app, raise_server_exceptions=True)


def _get(runs: Path, url: str = URL, *, shared: bool = True, **limits: int) -> Any:
    with _client(runs, shared=shared, **limits) as client:
        return client.get(url, headers=HEADERS)


def _size(cap: Path) -> int:
    return sum((cap / n).stat().st_size for n in FILES if (cap / n).exists())


def _values(cap: Path) -> int:
    big = 1 << 40
    total = scan_yaml(MANIFEST, big, big) * YAML_VALUE_WEIGHT
    for name in FILES:
        for line in (cap / name).read_bytes().splitlines():
            total += scan_json_line(line, big, big)
    return total


# ---------- unpaged: at the limit it is answered, one more is 413 ----------


@pytest.mark.parametrize("measure", ["bytes", "records", "values", "depth"])
def test_at_the_limit_it_is_answered_and_one_more_is_413(
    tmp_path: Path, measure: str
) -> None:
    cap = _capsule(tmp_path, _small_files())
    at, option, flag = {
        "bytes": (_size(cap), "max_diff_bytes", "--max-diff-bytes"),
        "records": (5, "max_diff_calls", "--max-diff-calls"),
        "values": (_values(cap), "max_diff_values", "--max-diff-values"),
        "depth": (4, "max_diff_depth", "--max-diff-depth"),
    }[measure]
    whole = _get(tmp_path, shared=False)
    allowed = _get(tmp_path, **{option: at})
    assert allowed.status_code == 200, allowed.text
    assert allowed.content == whole.content
    refused = _get(tmp_path, **{option: at - 1})
    assert refused.status_code == 413
    detail = refused.json()["detail"]
    assert detail.startswith("Not shown:")
    assert flag in detail and f"{at - 1:,}" in detail
    assert "`nova diff`" in detail


@pytest.mark.parametrize("name", FILES)
def test_every_record_file_counts_toward_the_byte_limit(tmp_path: Path, name: str) -> None:
    _capsule(tmp_path, {name: _lines([{"x": "y" * 500}])})
    response = _get(tmp_path, max_diff_bytes=100)
    assert response.status_code == 413
    assert "record files of this run" in response.json()["detail"]
    assert "?limit=" in response.json()["detail"]


def test_a_run_over_the_byte_limit_is_refused_without_parsing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(tmp_path, _small_files())

    def _read(*_: object, **__: object) -> None:
        raise AssertionError("a record file was read")

    monkeypatch.setattr(run_detail_read.RunRead, "_lines", _read)
    response = _get(tmp_path, max_diff_bytes=10)
    assert response.status_code == 413
    assert f"hold {_size(cap):,} bytes" in response.json()["detail"]


def test_the_defaults_apply_on_a_shared_server_and_behind_a_proxy_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(tmp_path, _small_files())
    monkeypatch.setattr(diff_limits, "DEFAULT_MAX_DIFF_BYTES", 10)
    assert _get(tmp_path).status_code == 413
    assert _get(tmp_path, shared=False).status_code == 200
    with _client(tmp_path, shared=False) as client:
        proxied = {**HEADERS, "x-forwarded-for": "10.0.0.1"}
        assert client.get(URL, headers=proxied).status_code == 413
    # An explicit limit is honoured on a local server too.
    assert _get(tmp_path, shared=False, max_diff_bytes=10).status_code == 413


@pytest.mark.parametrize("offset", [0, 1])
def test_a_linked_or_absent_record_file_reads_as_empty(tmp_path: Path, offset: int) -> None:
    cap = _capsule(tmp_path / "runs")
    outside = tmp_path / "outside.jsonl"
    outside.write_text(_lines([{"secret": "x" * 500}]))
    (cap / "trace.jsonl").symlink_to(outside)
    (cap / "model-calls.jsonl").symlink_to(outside)
    read = run_detail_read.RunRead(ReadLimits(max_bytes=100), offset, None)
    read.check_size(cap)
    detail = capsule_loader.load_full_capsule(cap, read.manifest, read.records, read.model_calls)
    assert detail["trace"] == detail["model_calls"] == detail["tool_calls"] == []


# ---------- paged: a large run is read a page at a time ----------


def _mixed_files() -> dict[str, str]:
    """Wire duplicates, unparsable and blank lines, and every line ending."""
    transport = {RECORD_ROLE_EXT: "transport", LOGICAL_CALL_ID_EXT: "mc-0"}
    models = [
        _model(0),
        _model(100, extensions=transport),
        _model(1),
        _model(101, extensions={**transport, LOGICAL_CALL_ID_EXT: "gone"}),
        _model(2),
    ]
    text = _lines(models[:2], "\r\n") + "\n" + "not json\n" + _lines(models[2:], "\r")
    return {
        "trace.jsonl": _lines([{"event": i} for i in range(6)]) + "[1, 2]\n",
        "model-calls.jsonl": text,
        "tool-calls.jsonl": _lines([{"tool_call_id": f"tc-{i}"} for i in range(4)])
        + '{"cut": ',
        "lineage.jsonl": "[" * 100_000 + "\n" + _lines([{"edge": 1}]),
    }


def _legacy_files() -> dict[str, str]:
    """A capsule from before the role marker: a wire record ahead of its SDK record."""
    records = []
    for i in range(3):
        request = [{"role": "user", "content": f"q{i}"}]
        wire = {
            "model_call_id": f"wire-{i}", "gen_ai.request.messages": request,
            "started_at": f"2026-01-01T00:00:0{i}.100Z",
            "finished_at": f"2026-01-01T00:00:0{i}.200Z",
        }
        sdk = {
            **wire, "model_call_id": f"sdk-{i}",
            "gen_ai.response.choices": [{"message": {"content": "a"}}],
            "started_at": f"2026-01-01T00:00:0{i}.000Z",
            "finished_at": f"2026-01-01T00:00:0{i}.300Z",
        }
        records += [wire, sdk]
    return {"model-calls.jsonl": _lines(records)}


@pytest.mark.parametrize("files", [_mixed_files(), _legacy_files()], ids=["marked", "legacy"])
@pytest.mark.parametrize("shared", [True, False])
def test_a_page_is_the_slice_of_the_whole_run(
    tmp_path: Path, files: dict[str, str], shared: bool
) -> None:
    _capsule(tmp_path, files)
    # A depth limit above the fixture's deep line would refuse; leave depth to the default.
    if shared:
        files = {k: v for k, v in files.items() if k != "lineage.jsonl"}
        (tmp_path / "run-a" / "lineage.jsonl").unlink(missing_ok=True)
    whole = _get(tmp_path, shared=False).json()
    assert whole["transport_model_calls"], "the fixture has transport records"
    with _client(tmp_path, shared=shared) as client:
        for offset, limit in [(0, 1), (1, 2), (2, 100), (50, 1), (1, None), (0, 3)]:
            query = f"offset={offset}" + (f"&limit={limit}" if limit else "")
            body = client.get(f"{URL}?{query}", headers=HEADERS).json()
            stop = None if limit is None else offset + limit
            assert body.pop("page") == {
                "offset": offset, "limit": limit,
                "totals": {name: len(whole[name]) for name in LISTS},
            }
            assert body == {**whole, **{n: whole[n][offset:stop] for n in LISTS}}


def test_a_large_run_is_answered_a_page_at_a_time(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, {
        "trace.jsonl": _lines([{"event": i, "pad": "x" * 100} for i in range(200)]),
        "model-calls.jsonl": _lines([_model(i) for i in range(200)]),
    })
    limit = _size(cap) // 5
    assert _get(tmp_path, max_diff_bytes=limit).status_code == 413
    page = _get(tmp_path, f"{URL}?limit=5&offset=190", max_diff_bytes=limit)
    assert page.status_code == 200, page.text
    assert [r["event"] for r in page.json()["trace"]] == list(range(190, 195))
    assert page.json()["page"]["totals"]["model_calls"] == 200


def test_a_paged_request_does_not_load_whole_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(tmp_path, _small_files())

    def _whole(*_: object, **__: object) -> None:
        raise AssertionError("a whole record file was loaded")

    monkeypatch.setattr(capsule_loader, "load_jsonl_counted", _whole)
    for shared in (True, False):
        assert _get(tmp_path, f"{URL}?limit=1", shared=shared).status_code == 200


def test_a_page_holding_too_much_is_413_naming_a_smaller_page(tmp_path: Path) -> None:
    records = [{"event": i, "pad": "x" * 100} for i in range(10)]
    _capsule(tmp_path, {"trace.jsonl": _lines(records)})
    two = sum(len(json.dumps(r)) for r in records[:2])
    assert _get(tmp_path, f"{URL}?limit=2", max_diff_bytes=two).status_code == 200
    response = _get(tmp_path, f"{URL}?limit=2", max_diff_bytes=two - 1)
    assert response.status_code == 413
    assert "smaller `limit`" in response.json()["detail"]
    assert "--max-diff-bytes" in response.json()["detail"]


def test_a_page_over_the_value_limit_is_413_and_lines_outside_it_do_not_add_up(
    tmp_path: Path,
) -> None:
    _capsule(tmp_path, {"trace.jsonl": _lines([{"a": [1] * 20}] * 10)})
    big = 1 << 40
    one = scan_json_line(json.dumps({"a": [1] * 20}).encode(), big, big)
    base = YAML_VALUE_WEIGHT * scan_yaml(MANIFEST, big, big)
    assert _get(tmp_path, f"{URL}?limit=1", max_diff_values=base + one).status_code == 200
    assert _get(tmp_path, f"{URL}?limit=2", max_diff_values=base + one).status_code == 413


def test_one_line_over_a_limit_is_413_even_outside_the_page(tmp_path: Path) -> None:
    _capsule(tmp_path, {"trace.jsonl": _lines([{"a": 1}, {"pad": "x" * 5_000}])})
    assert _get(tmp_path, f"{URL}?limit=1", max_diff_bytes=1_000).status_code == 413
    assert _get(tmp_path, f"{URL}?limit=1", max_diff_values=50).status_code == 200
    _capsule(tmp_path / "b", {"trace.jsonl": _lines([{"a": 1}, {"a": [1] * 100}])})
    assert _get(tmp_path / "b", f"{URL}?limit=1", max_diff_values=50).status_code == 413


def test_paged_model_calls_are_held_to_the_record_limit(tmp_path: Path) -> None:
    _capsule(tmp_path, {
        "model-calls.jsonl": _lines([_model(i) for i in range(5)]),
        "tool-calls.jsonl": _lines([{"tool_call_id": f"tc-{i}"} for i in range(20)]),
    })
    url = f"{URL}?limit=1"
    assert _get(tmp_path, url, max_diff_calls=5).status_code == 200
    response = _get(tmp_path, url, max_diff_calls=4)
    assert response.status_code == 413
    detail = response.json()["detail"]
    assert "model-call records" in detail and "--max-diff-calls" in detail
    assert "smaller" not in detail


# ---------- the projection the paged read classifies ----------


def test_the_projection_keeps_ids_apart_and_together_as_the_records_do() -> None:
    def marked(role: str, logical: object, cid: object) -> dict[str, Any]:
        return {
            "model_call_id": cid,
            "extensions": {RECORD_ROLE_EXT: role, LOGICAL_CALL_ID_EXT: logical},
        }

    records = [
        marked("logical", "5", "5"),
        marked("transport", 5, "w-1"),  # a number naming the call "5"
        marked("transport", "gone", "w-2"),
        marked("transport", "gone", "w-3"),
        marked("transport", "", ""),
        marked("transport", "\ud800", "w-4"),
        marked("logical", "\ud800", "\ud800"),
    ]
    slim = [role_projection(r) for r in records]
    assert [(r.role, r.counts) for r in classify_model_calls(slim)] == [
        (r.role, r.counts) for r in classify_model_calls(records)
    ]


@pytest.mark.parametrize("files", [_mixed_files(), _legacy_files()], ids=["marked", "legacy"])
def test_the_projection_classifies_as_the_record_does(files: dict[str, str]) -> None:
    records = []
    for line in files["model-calls.jsonl"].splitlines():
        if line.startswith("{"):
            records.append(json.loads(line))
    slim = [role_projection(r) for r in records]
    assert [(r.role, r.counts) for r in classify_model_calls(slim)] == [
        (r.role, r.counts) for r in classify_model_calls(records)
    ]
    assert "question" not in json.dumps(slim) and '"q0"' not in json.dumps(slim)


# ---------- a run found by the run id in its manifest ----------

RUN_ID = "01JZZZZZZZZZZZZZZZZZZZZZZA"
BY_ID = f"/api/runs/{RUN_ID}"


def _renamed_capsule(runs: Path, extra: str = "") -> None:
    cap = runs / "a-directory"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {RUN_ID}\n{extra}")


def _read_from_disk(response: Any) -> bool:
    """True when the run's capsule was found; else at most its indexed summary is sent."""
    if response.status_code == 404:
        return False
    assert response.status_code == 200, response.text
    return response.json().get("capsule_available", True)


@pytest.mark.parametrize(
    ("extra", "limit"),
    [
        ("note: " + "x" * 500 + "\n", {"max_diff_manifest_bytes": 200}),
        ("many: [" + ", ".join(["1"] * 100) + "]\n", {"max_diff_values": 200}),
        ("deep: " + "[" * 20 + "]" * 20 + "\n", {"max_diff_depth": 10}),
    ],
    ids=["bytes", "values", "depth"],
)
def test_the_run_id_lookup_leaves_out_a_manifest_over_a_limit(
    tmp_path: Path, extra: str, limit: dict[str, int]
) -> None:
    _renamed_capsule(tmp_path, extra)
    assert not _read_from_disk(_get(tmp_path, BY_ID, **limit))
    assert _read_from_disk(_get(tmp_path, BY_ID, shared=False))


@pytest.mark.parametrize(("most", "parsed"), [(200, 0), (10_000, 1)])
def test_the_run_id_lookup_does_not_parse_a_manifest_over_a_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, most: int, parsed: int
) -> None:
    _renamed_capsule(tmp_path, "note: " + "x" * 500 + "\n")
    built: list[str] = []
    real = _bounded_yaml.safe_load_capsule
    monkeypatch.setattr(
        _bounded_yaml, "safe_load_capsule", lambda text: built.append(text) or real(text)
    )
    unlimited = sys.maxsize
    token = serve_app._request_bounds.set((unlimited, unlimited, unlimited, unlimited, most))
    try:
        found = serve_app._ManifestRunIdIndex().lookup(RUN_ID, tmp_path)
    finally:
        serve_app._request_bounds.reset(token)
    assert (found is not None, len(built)) == (bool(parsed), parsed)


def test_the_run_id_lookup_finds_a_manifest_within_the_limits(tmp_path: Path) -> None:
    _renamed_capsule(tmp_path)
    size = (tmp_path / "a-directory" / "capsule.yaml").stat().st_size
    assert _read_from_disk(_get(tmp_path, BY_ID))
    assert _read_from_disk(_get(tmp_path, BY_ID, max_diff_manifest_bytes=size))
    assert not _read_from_disk(_get(tmp_path, BY_ID, max_diff_manifest_bytes=size - 1))


def test_the_lookup_of_one_set_of_limits_does_not_serve_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _renamed_capsule(tmp_path, "note: " + "x" * 500 + "\n")
    monkeypatch.setattr(diff_limits, "DEFAULT_MAX_DIFF_MANIFEST_BYTES", 200)
    proxied = {**HEADERS, "x-forwarded-for": "10.0.0.1"}
    with _client(tmp_path, shared=False) as client:
        for _ in range(2):
            assert not _read_from_disk(client.get(BY_ID, headers=proxied))
            assert _read_from_disk(client.get(BY_ID, headers=HEADERS))


# ---------- what a paged read holds, and where it runs ----------


@pytest.mark.parametrize(
    "field", ["model_call_id", "started_at", "finished_at", "logical_call_id"]
)
def test_a_paged_read_keeps_a_fixed_amount_of_each_other_model_call(
    tmp_path: Path, field: str
) -> None:
    def record(i: int) -> dict[str, Any]:
        big = "x" * 200_000 + str(i)
        logical = big if field == "logical_call_id" else f"mc-{i}"
        extensions = {RECORD_ROLE_EXT: "logical", LOGICAL_CALL_ID_EXT: logical}
        out = _model(i, extensions=extensions)
        if field != "logical_call_id":
            out[field] = big
        return out

    cap = _capsule(tmp_path, {"model-calls.jsonl": _lines([record(i) for i in range(100)])})
    read = run_detail_read.RunRead(ReadLimits(), 0, 1)
    tracemalloc.start()
    try:
        detail = capsule_loader.load_full_capsule(
            cap, read.manifest, read.records, read.model_calls
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(detail["model_calls"]) == 1
    assert peak < 8_000_000, f"{peak:,} bytes held for one record of 200 KB"


def test_a_paged_read_is_bounded_by_ten_times_the_byte_limit(tmp_path: Path) -> None:
    record = json.dumps({"pad": "x" * 88}) + "\n"
    assert len(record) == 100
    _capsule(tmp_path, {"trace.jsonl": record * 100})
    url = f"{URL}?limit=1"
    assert _get(tmp_path, url, max_diff_bytes=1_000).status_code == 200
    response = _get(tmp_path, url, max_diff_bytes=999)
    assert response.status_code == 413
    detail = response.json()["detail"]
    assert "10,000 bytes" in detail and "9,990 bytes for a paged read" in detail
    assert "--max-diff-bytes" in detail and "`nova diff`" in detail
    # Unpaged, such a run is not told to ask for pages that would be refused too.
    assert "?limit=" not in _get(tmp_path, max_diff_bytes=999).json()["detail"]


def test_a_bounded_read_leaves_the_event_loop_and_runs_one_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(tmp_path, _small_files())
    real = run_detail_read.RunRead.records
    running: list[str] = []
    most: list[int] = []
    on_loop: list[str] = []

    def records(self: Any, capsule_dir: Path, name: str) -> Any:
        try:
            asyncio.get_running_loop()
            on_loop.append(name)
        except RuntimeError:
            pass
        if name == "trace.jsonl":
            running.append(name)
            most.append(len(running))
            time.sleep(0.2)
            running.pop()
        return real(self, capsule_dir, name)

    monkeypatch.setattr(run_detail_read.RunRead, "records", records)
    with _client(tmp_path) as client, ThreadPoolExecutor(3) as pool:
        urls = [URL, f"{URL}?limit=1", f"{URL}?offset=1"]
        answers = list(pool.map(lambda u: client.get(u, headers=HEADERS), urls))
    assert [a.status_code for a in answers] == [200, 200, 200]
    assert on_loop == []
    assert max(most) == 1


def test_a_file_that_grows_past_the_paged_bound_is_refused_not_cut_short(
    tmp_path: Path,
) -> None:
    """The check of sizes is skipped, as for a file that grew after it."""
    cap = _capsule(tmp_path, {"trace.jsonl": _lines([{"pad": "x" * 90}] * 100)})
    read = run_detail_read.RunRead(ReadLimits(max_bytes=500), 0, 1)
    with pytest.raises(ComparisonTooLargeError) as refused:
        capsule_loader.load_full_capsule(cap, read.manifest, read.records, read.model_calls)
    assert (refused.value.measure, refused.value.limit) == ("run_bytes", 5_000)


# ---------- a run that changes between the two passes over its model calls ----------


@pytest.mark.parametrize(
    "change", ["rewritten", "rewritten_longer", "truncated", "replaced"]
)
def test_a_run_changed_between_the_two_passes_is_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    cap = _capsule(tmp_path, {"model-calls.jsonl": _lines([_model(i) for i in range(5)])})
    path = cap / "model-calls.jsonl"
    real = run_detail_read.classify_model_calls

    def between_passes(records: Any) -> Any:
        before = path.stat()
        other = _lines([_model(i + 5) for i in range(5)])  # the same size
        if change == "rewritten":
            path.write_text(other)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        elif change == "rewritten_longer":
            path.write_text(other + _lines([_model(3)]))
        elif change == "truncated":
            os.truncate(path, before.st_size // 2)
        else:
            fresh = tmp_path / "fresh.jsonl"
            fresh.write_text(other)
            os.utime(fresh, ns=(before.st_atime_ns, before.st_mtime_ns))
            os.replace(fresh, path)
        return real(records)

    monkeypatch.setattr(run_detail_read, "classify_model_calls", between_passes)
    response = _get(tmp_path, f"{URL}?limit=2")
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "Not shown: run changed while reading, retry."


@pytest.mark.parametrize("during", ["first_pass", "between_passes"])
def test_a_run_appended_to_while_it_is_read_still_returns_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    """As a running capture does. The page is of the file as the read began."""
    cap = _capsule(tmp_path, {"model-calls.jsonl": _lines([_model(i) for i in range(5)])})
    name = "role_projection" if during == "first_pass" else "classify_model_calls"
    real = getattr(run_detail_read, name)
    appended: list[bool] = []

    def append_once(value: Any) -> Any:
        if not appended:
            appended.append(True)
            with (cap / "model-calls.jsonl").open("a") as out:
                out.write(_lines([_model(9)]))
        return real(value)

    monkeypatch.setattr(run_detail_read, "_CHUNK", 64)  # several reads of the file
    monkeypatch.setattr(run_detail_read, name, append_once)
    response = _get(tmp_path, f"{URL}?offset=3&limit=10")
    assert appended and response.status_code == 200, response.text
    body = response.json()
    assert [r["model_call_id"] for r in body["model_calls"]] == ["mc-3", "mc-4"]
    assert body["page"]["totals"]["model_calls"] == 5


# ---------- one record as large as the byte limit ----------


@pytest.mark.parametrize("limit", [1, None], ids=["paged", "unpaged"])
def test_one_record_near_the_byte_limit_is_read_in_bounded_memory(
    tmp_path: Path, limit: int | None
) -> None:
    """Text held at four bytes a character, the worst text measured (ADR-0339).

    Measured with tracemalloc on Python 3.12: 3.3 times the record unpaged and 3.5 times
    paged, from 6.2 and 8.2 before. Both bounds are four. The record is read once into
    bytes, decoded in pieces (``bytes.decode`` sizes its buffer at four characters a
    byte, 16 MB above the text for 4 MB of emoji), and no line or record outlives its use.
    """
    most = 4_000_000
    bound = 4 * most
    record = _model(0)
    record["gen_ai.request.messages"] = [
        {"role": "user", "content": "\U0001F600" * ((most - 1_000) // 4)}
    ]
    line = json.dumps(record, ensure_ascii=False) + "\n"
    assert most - 1_000 < len(line.encode()) <= most
    cap = _capsule(tmp_path, {"model-calls.jsonl": line})
    read = run_detail_read.RunRead(ReadLimits(max_bytes=most), 0, limit)
    tracemalloc.start()
    try:
        read.check_size(cap)
        detail = capsule_loader.load_full_capsule(
            cap, read.manifest, read.records, read.model_calls
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(detail["model_calls"]) == 1
    assert peak < bound, f"{peak:,} bytes held for a record of {most:,}"


# ---------- decoding a long line in pieces ----------


@pytest.mark.parametrize("piece", [1, 2, 3, 5, 64])
def test_a_line_decoded_in_pieces_is_the_text_decoded_at_once(
    monkeypatch: pytest.MonkeyPatch, piece: int
) -> None:
    """Pieces that end inside a multi-byte character change nothing."""
    monkeypatch.setattr(run_detail_read, "_DECODE_PIECE", piece)
    text = '{"a": "h\u00e9llo \u4e16\u754c \U0001F600 \\u00e9 end"}'
    assert run_detail_read._decode(text.encode()) == text
    assert run_detail_read._parse(text.encode()) == {"a": "h\u00e9llo \u4e16\u754c \U0001F600 \u00e9 end"}


@pytest.mark.parametrize(
    "bad",
    [b'{"a": "\xff"}', b'{"a": "\xf0\x9f"}', b'{"a": "x"}\xe4\xb8', b"\xef\xbb\xbf{}"],
    ids=["invalid-byte", "truncated-inside", "truncated-at-end", "bom"],
)
def test_a_line_that_is_not_json_text_is_skipped_as_it_was(
    monkeypatch: pytest.MonkeyPatch, bad: bytes
) -> None:
    """Invalid UTF-8, a cut character or a BOM: no record, with long or short pieces."""
    for piece in (1, 1 << 16):
        monkeypatch.setattr(run_detail_read, "_DECODE_PIECE", piece)
        assert run_detail_read._parse(bad) is None
