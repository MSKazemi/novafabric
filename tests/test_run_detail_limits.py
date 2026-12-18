"""The limits on ``GET /api/runs/{run_id}`` and its paged reads (ADR-0339).

A shared server holds one run's record files to the same limits as a
comparison. A paged request reads the run line by line and keeps only the page.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.capture.record_roles import (
    LOGICAL_CALL_ID_EXT,
    RECORD_ROLE_EXT,
    classify_model_calls,
    role_projection,
)
from novafabric.diff._engine import ReadLimits
from novafabric.diff._shape import YAML_VALUE_WEIGHT, scan_json_line, scan_yaml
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
    _capsule(tmp_path, _small_files())

    def _parsed(*_: object, **__: object) -> None:
        raise AssertionError("a record was parsed")

    monkeypatch.setattr(run_detail_read, "_parse", _parsed)
    assert _get(tmp_path, max_diff_bytes=10).status_code == 413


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
    limit = _size(cap) // 10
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
