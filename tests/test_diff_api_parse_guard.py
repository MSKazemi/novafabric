"""The value, depth and manifest-size limits of ``GET /api/diff`` (ADR-0339).

They are applied to the text before it is parsed.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.diff import _engine  # noqa: E402
from novafabric.diff._engine import ComparisonTooLargeError, DiffEngine, ReadLimits  # noqa: E402
from novafabric.diff._shape import (  # noqa: E402
    YAML_VALUE_WEIGHT,
    TooDeepError,
    TooManyValuesError,
    scan_json_line,
    scan_yaml,
)
from novafabric.serve import diff_limits  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
URL = "/api/diff?run_a=run-a&run_b=run-b"
SETTINGS = (
    "NOVA_SERVE_MAX_DIFF_CALLS", "NOVA_SERVE_MAX_DIFF_BYTES", "NOVA_SERVE_MAX_DIFF_VALUES",
    "NOVA_SERVE_MAX_DIFF_DEPTH", "NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES",
    "NOVA_OIDC_ISSUER", "NOVA_OIDC_CLIENT_ID",
)
ANY = 10**9


@pytest.fixture(autouse=True)
def _no_setting_from_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _capsule(
    tmp_path: Path, name: str, *, tools: str = "", manifest: str = "", env: str = ""
) -> Path:
    cap = tmp_path / "runs" / name
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(manifest or f"run_id: {name}\n")
    (cap / "env.lock").write_text(env)
    (cap / "model-calls.jsonl").write_text("")
    (cap / "tool-calls.jsonl").write_text(tools)
    return cap


def _pair(tmp_path: Path, **kwargs: str) -> None:
    for name in ("run-a", "run-b"):
        _capsule(tmp_path, name, **kwargs)


def _client(tmp_path: Path, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
            static_dir=None, **kwargs,
        )
    )


def _get(tmp_path: Path, url: str = URL, **kwargs: Any) -> Any:
    with _client(tmp_path, **kwargs) as client:
        return client.get(url, headers=HEADERS)


def _nested(levels: int) -> str:
    """One record whose deepest array is *levels* deep, the record included."""
    return '{"arguments":' + "[" * (levels - 1) + "]" * (levels - 1) + "}\n"


# ---------- the scanner ----------


@pytest.mark.parametrize(
    ("line", "values"),
    [
        (b'{"a":1}', 3),  # an opening brace two, a colon one
        (b"[{},{}]", 7),
        (b'{"a":"{[,:]}"}', 3),
        (b'{"a\\"[":"\\\\","b":"\\\\\\"]{"}', 5),
        ('{"é😀,":"[\\u0022,"}'.encode(), 3),
    ],
)
def test_structure_is_counted_outside_strings(line: bytes, values: int) -> None:
    assert scan_json_line(line, ANY, ANY) == values


def test_the_scanner_stops_at_the_limit_and_at_the_depth() -> None:
    assert scan_json_line(b"[[1,2]]", 5, 2) == 5
    with pytest.raises(TooManyValuesError):
        scan_json_line(b"[[1,2]]", 4, 2)
    with pytest.raises(TooDeepError):
        scan_json_line(b"[[1,2]]", 5, 1)
    with pytest.raises(TooDeepError):
        scan_json_line(b"[" * 100_000, ANY, 100)


@pytest.mark.parametrize("line", [b'"' + b'\\"' * 200_000, b'"' * 200_001, b"\\" * 200_001])
def test_a_broken_line_is_scanned_in_linear_time(line: bytes) -> None:
    started = time.perf_counter()
    scan_json_line(line, ANY, ANY)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("a: 1\n", 3),  # mapping, key, value
        ("a: [x, y]\n", 5),
        ("a: {b: [1]}\n", 6),
    ],
)
def test_yaml_values_are_counted(text: str, values: int) -> None:
    assert scan_yaml(text, ANY, ANY) == values


def test_the_yaml_scanner_stops_at_the_limit_and_at_the_depth() -> None:
    assert scan_yaml("a: [x]\n", 4, 2) == 4
    with pytest.raises(TooManyValuesError):
        scan_yaml("a: [x]\n", 3, 2)
    with pytest.raises(TooDeepError):
        scan_yaml("a: [x]\n", 4, 1)


def test_a_number_too_long_to_convert_is_a_skipped_line(tmp_path: Path) -> None:
    _pair(tmp_path, tools='{"n":' + "1" * 10_000 + "}\n")
    response = _get(tmp_path)
    assert response.status_code == 200
    assert response.json()["skipped_malformed_lines"]["a"]["tool_calls"] == 1


# ---------- call files over a limit ----------


def test_a_call_file_over_the_value_limit_is_refused_before_it_is_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = '{"arguments":[' + ",".join(["{}"] * 700_000) + "]}\n"
    _capsule(tmp_path, "run-a", tools=line)
    _capsule(tmp_path, "run-b", tools=line)
    parsed: list[int] = []
    real = json.loads

    def spy(text: str, *args: Any, **kwargs: Any) -> Any:
        parsed.append(len(text))
        return real(text, *args, **kwargs)

    # The engine's own parser only.
    monkeypatch.setattr(
        _engine, "json",
        SimpleNamespace(loads=spy, dumps=json.dumps, JSONDecodeError=json.JSONDecodeError),
    )
    response = _get(tmp_path)  # the shared-server defaults
    assert response.status_code == 413
    detail = response.json()["detail"]
    for part in (
        "values", f"{diff_limits.DEFAULT_MAX_DIFF_VALUES:,}", "--max-diff-values",
        "NOVA_SERVE_MAX_DIFF_VALUES", "nova diff run-a run-b",
    ):
        assert part in detail
    # The first run's line fits and is parsed; the one that does not never is.
    assert parsed.count(len(line.strip())) == 1


@pytest.mark.parametrize(("option", "exact", "words"), [
    # Per run: 7 in the record ({ : [ [), and the manifest's 3 YAML values.
    ("max_diff_values", 2 * (7 + 3 * YAML_VALUE_WEIGHT), "values"),
    ("max_diff_depth", 3, "nested"),
])
def test_at_the_limit_it_is_answered_and_one_more_is_413(
    tmp_path: Path, option: str, exact: int, words: str
) -> None:
    _pair(tmp_path, tools='{"arguments":[[]]}\n')  # 3 deep
    assert _get(tmp_path, **{option: exact}).status_code == 200
    response = _get(tmp_path, **{option: exact - 1})
    assert response.status_code == 413
    assert words in response.json()["detail"]
    assert f"--{option.replace('_', '-')}" in response.json()["detail"]


def test_deep_nesting_is_413_by_default_and_never_a_500(tmp_path: Path) -> None:
    _pair(tmp_path, tools=_nested(diff_limits.DEFAULT_MAX_DIFF_DEPTH + 1))
    assert _get(tmp_path).status_code == 413
    _capsule(tmp_path, "run-c", tools="[" * 200_000 + "\n")
    assert _get(tmp_path, "/api/diff?run_a=run-c&run_b=run-c").status_code == 413


def test_without_a_depth_limit_a_line_too_deep_to_parse_is_a_skipped_line(tmp_path: Path) -> None:
    deep = "[" * 200_000 + "\n"
    _pair(tmp_path, tools=deep)
    response = _get(tmp_path, loopback_bind=True)
    assert response.status_code == 200
    assert response.json()["skipped_malformed_lines"]["a"]["tool_calls"] == 1
    report = DiffEngine().compare(tmp_path / "runs" / "run-a", tmp_path / "runs" / "run-b")
    assert report.skipped_malformed_lines["b"]["tool_calls"] == 1


# ---------- capsule.yaml and env.lock ----------


@pytest.mark.parametrize("which", ["manifest", "env"])
def test_an_oversize_manifest_or_lock_is_413(tmp_path: Path, which: str) -> None:
    text = "run_id: run-a\nnote: " + "x" * 500 + "\n"
    _pair(tmp_path, **{which: text})
    assert _get(tmp_path, max_diff_manifest_bytes=len(text)).status_code == 200
    response = _get(tmp_path, max_diff_manifest_bytes=len(text) - 1)
    assert response.status_code == 413
    detail = response.json()["detail"]
    assert "--max-diff-manifest-bytes" in detail and f"{len(text) - 1:,}" in detail
    assert ("capsule.yaml" if which == "manifest" else "env.lock") in detail


@pytest.mark.parametrize("which", ["manifest", "env"])
def test_a_manifest_or_lock_over_the_value_limit_is_413(tmp_path: Path, which: str) -> None:
    _pair(tmp_path, **{which: "a: [" + ", ".join(["x"] * 100) + "]\n"})
    response = _get(tmp_path, max_diff_values=500)
    assert response.status_code == 413
    assert "values" in response.json()["detail"]


def test_yaml_too_deep_is_413_by_default_and_422_without_a_limit(tmp_path: Path) -> None:
    _pair(tmp_path, env="a: " + "[" * 3000 + "]" * 3000 + "\n")
    assert _get(tmp_path).status_code == 413
    assert _get(tmp_path, loopback_bind=True).status_code == 422


def test_run_detail_refuses_the_same_manifest(tmp_path: Path) -> None:
    text = "run_id: run-a\nnote: " + "x" * 500 + "\n"
    _capsule(tmp_path, "run-a", manifest=text)
    url = "/api/runs/run-a"
    assert _get(tmp_path, url, max_diff_manifest_bytes=len(text)).status_code == 200
    response = _get(tmp_path, url, max_diff_manifest_bytes=len(text) - 1)
    assert response.status_code == 413
    assert "--max-diff-manifest-bytes" in response.json()["detail"]
    _capsule(tmp_path, "run-b", manifest="a: [" + ", ".join(["x"] * 100) + "]\n")
    assert _get(tmp_path, "/api/runs/run-b", max_diff_values=500).status_code == 413


@pytest.mark.parametrize("loopback", [True, False], ids=["local", "shared"])
def test_run_detail_maps_an_entry_refused_while_loading_to_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: bool
) -> None:
    """A file that stops being a regular file after the top-level check is 422, never a 500."""
    import novafabric.serve.app as serve_app
    from novafabric._capsule_fs import CapsuleSpecialFileError

    def swapped(*args: Any, **kwargs: Any) -> Any:
        raise CapsuleSpecialFileError("tool-calls.jsonl is not a regular file")

    _capsule(tmp_path, "run-a")
    monkeypatch.setattr(serve_app, "load_full_capsule", swapped)
    response = _get(tmp_path, "/api/runs/run-a", loopback_bind=loopback)
    assert response.status_code == 422, response.text
    assert "not a regular file" in response.json()["detail"]


# ---------- on a shared server, off on a local one, explicit honoured ----------


def test_a_local_server_has_no_parse_guard_by_default(tmp_path: Path) -> None:
    _pair(tmp_path, tools=_nested(diff_limits.DEFAULT_MAX_DIFF_DEPTH + 1))
    assert _get(tmp_path, loopback_bind=True).status_code == 200
    assert _get(tmp_path, loopback_bind=True, max_diff_depth=3).status_code == 413


@pytest.mark.parametrize(("variable", "value"), [
    ("NOVA_SERVE_MAX_DIFF_VALUES", "3"),
    ("NOVA_SERVE_MAX_DIFF_DEPTH", "1"),
    ("NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES", "3"),
])
def test_the_environment_sets_each_guard_in_both_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    _pair(tmp_path, tools='{"arguments":[[]]}\n')
    monkeypatch.setenv(variable, value)
    assert _get(tmp_path, loopback_bind=True).status_code == 413
    assert _get(tmp_path).status_code == 413


def test_the_default_guards() -> None:
    assert diff_limits.max_diff_values() == 2_400_000
    assert diff_limits.max_diff_depth() == 100
    assert diff_limits.max_diff_manifest_bytes() == 4_000_000
    assert diff_limits.max_diff_values(shared=False) is None


def test_the_value_default_admits_the_record_cap_of_small_records() -> None:
    """100,000 records of the shape the measurements use, and their two manifests."""
    model = {
        "model_call_id": "MC-1", "parent_span_id": "root", "gen_ai.system": "openai",
        "gen_ai.request.model": "model-x",
        "gen_ai.request.messages": [{"role": "user", "content": "step 1"}],
        "gen_ai.response.choices": [{"index": 0, "message": {"content": "answer"}}],
    }
    tool = {
        "tool_call_id": "TC-1", "tool_name": "search", "arguments": {"n": 1},
        "result": "result", "status": "success",
    }
    pair = sum(scan_json_line(json.dumps(r).encode(), ANY, ANY) for r in (model, tool))
    assert 50_000 * pair <= diff_limits.DEFAULT_MAX_DIFF_VALUES


def test_nested_objects_count_toward_the_depth(tmp_path: Path) -> None:
    depth = 5
    line = '{"arguments":' + '{"k":' * (depth - 1) + "1" + "}" * (depth - 1) + "}\n"
    _pair(tmp_path, tools=line)
    assert _get(tmp_path, max_diff_depth=depth).status_code == 200
    response = _get(tmp_path, max_diff_depth=depth - 1)
    assert response.status_code == 413
    assert "--max-diff-depth" in response.json()["detail"]


def test_a_report_within_every_limit_equals_the_unguarded_report(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    for name, reply in (("run-a", "first"), ("run-b", "second")):
        model = {
            "model_call_id": f"MC-{name}", "parent_span_id": "root", "gen_ai.system": "openai",
            "gen_ai.request.model": "model-x", "started_at": "2026-01-01T00:00:00Z",
            "gen_ai.request.messages": [{"role": "user", "content": {"parts": [["step"]]}}],
            "gen_ai.response.choices": [{"index": 0, "message": {"content": reply}}],
        }
        tool = {
            "tool_call_id": f"TC-{name}", "tool_name": "search", "arguments": {"q": {"n": [1]}},
            "result": reply, "status": "success",
        }
        cap = _capsule(
            tmp_path, name, tools=json.dumps(tool) + "\n",
            manifest=f"run_id: {name}\ntags: [a, b]\n", env="python:\n  version: '3.12'\n",
        )
        (cap / "model-calls.jsonl").write_text(json.dumps(model) + "\n")
    limits = ReadLimits(
        max_records=10, max_bytes=ANY, max_values=10_000, max_depth=20,
        max_manifest_bytes=10_000,
    )
    guarded = DiffEngine().compare(runs / "run-a", runs / "run-b", limits=limits)
    unguarded = DiffEngine().compare(runs / "run-a", runs / "run-b")
    assert guarded.has_changes
    assert json.dumps(asdict(guarded), sort_keys=True, default=str) == json.dumps(
        asdict(unguarded), sort_keys=True, default=str
    )


def test_the_engine_raises_within_the_limits_it_is_given(tmp_path: Path) -> None:
    _pair(tmp_path, tools='{"arguments":[[]]}\n')
    runs = tmp_path / "runs"
    with pytest.raises(ComparisonTooLargeError) as refused:
        DiffEngine().compare(
            runs / "run-a", runs / "run-b",
            limits=ReadLimits(max_records=10, max_bytes=ANY, max_values=17),
        )
    assert (refused.value.measure, refused.value.limit) == ("values", 17)


def test_nova_diff_has_no_parse_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.cli.main import app as cli

    for name in ("NOVA_SERVE_MAX_DIFF_VALUES", "NOVA_SERVE_MAX_DIFF_DEPTH"):
        monkeypatch.setenv(name, "1")
    _pair(tmp_path, tools='{"arguments":[[]]}\n')
    runs = tmp_path / "runs"
    result = CliRunner().invoke(cli, ["diff", str(runs / "run-a"), str(runs / "run-b")])
    assert result.exit_code == 0, result.output


def test_nova_serve_passes_the_guard_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    import novafabric.serve.app as serve_app
    from novafabric.cli.main import app as cli

    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_TOKEN", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    seen: dict[str, Any] = {}
    real = serve_app.create_app

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(serve_app, "create_app", spy)
    result = CliRunner().invoke(cli, [
        "serve", "--experimental", "--no-browser", "--port", "4397",
        "--max-diff-values", "5", "--max-diff-depth", "6", "--max-diff-manifest-bytes", "7",
    ])
    assert result.exit_code == 0, result.output
    assert (
        seen["max_diff_values"], seen["max_diff_depth"], seen["max_diff_manifest_bytes"]
    ) == (5, 6, 7)
