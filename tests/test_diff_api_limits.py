"""The two limits on ``GET /api/diff`` and opt-in paging (issue #270).

The API refuses a comparison whose two runs' model-call and tool-call files hold
more records, or more bytes, than its limits. ``nova diff`` has no limit. ``limit``/``offset`` slice what is sent, never
what is counted.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.diff._engine import (
    CapsuleFileError,
    ComparisonTooLargeError,
    DiffEngine,
    ReadLimits,
    call_record_bytes,
    count_call_records,
)
from novafabric.serve import diff_limits
from novafabric.serve.app import create_app
from novafabric.serve.diff_limits import (
    DEFAULT_MAX_DIFF_BYTES,
    DEFAULT_MAX_DIFF_CALLS,
    ENV_MAX_DIFF_BYTES,
    ENV_MAX_DIFF_CALLS,
    max_diff_bytes,
    max_diff_calls,
)

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
URL = "/api/diff?run_a=run-a&run_b=run-b"


@pytest.fixture(autouse=True)
def _no_cap_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_MAX_DIFF_CALLS, raising=False)
    monkeypatch.delenv(ENV_MAX_DIFF_BYTES, raising=False)
    monkeypatch.delenv("NOVA_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("NOVA_OIDC_CLIENT_ID", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_ALLOWED_HOSTS", raising=False)


def _lines(records: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


def _model(i: int, reply: str = "same") -> dict[str, Any]:
    return {
        "model_call_id": f"mc-{i}",
        "gen_ai.request.messages": [{"role": "user", "content": f"question {i}"}],
        "gen_ai.response.choices": [{"message": {"content": reply}}],
    }


def _tool(i: int) -> dict[str, Any]:
    return {"tool_call_id": f"tc-{i}", "tool_name": "search", "arguments": {"n": i}}


def _capsule(runs: Path, name: str, *, models: str = "", tools: str = "") -> Path:
    cap = runs / name
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
    (cap / "env.lock").write_text("")
    (cap / "model-calls.jsonl").write_text(models)
    (cap / "tool-calls.jsonl").write_text(tools)
    return cap


def _pair(runs: Path, *, models: int = 3, tools: int = 2) -> None:
    """Both runs hold ``models`` model calls and ``tools`` tool calls; replies differ."""
    for name, reply in (("run-a", "before"), ("run-b", "after")):
        _capsule(
            runs, name,
            models=_lines([_model(i, reply) for i in range(models)]),
            tools=_lines([_tool(i) for i in range(tools)]),
        )


def _record_bytes(runs: Path) -> int:
    return sum(p.stat().st_size for p in runs.glob("run-[ab]/*-calls.jsonl"))


def _client(tmp_path: Path, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
            static_dir=None, **kwargs,
        )
    )


# ---------- counting ----------


def test_count_is_of_non_blank_lines_in_both_call_files(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run", models='{"a":1}\n\n  \nnot json\r{"b":2}\r\n', tools='{"c":3}')
    # Four lines the engine would read in the model file (one of them unreadable), one tool call.
    assert count_call_records(cap) == 4


def test_count_of_a_capsule_without_call_files_is_zero(tmp_path: Path) -> None:
    (tmp_path / "run").mkdir()
    assert count_call_records(tmp_path / "run") == 0


# ---------- the cap ----------


def test_at_the_cap_the_comparison_is_answered(tmp_path: Path) -> None:
    _pair(tmp_path / "runs")  # 10 records
    with _client(tmp_path, max_diff_calls=10) as client:
        res = client.get(URL, headers=HEADERS)
    assert res.status_code == 200, res.text
    assert len(res.json()["report"]["model_call_pairs"]) == 3


@pytest.mark.parametrize("query", ["", "&limit=1"])
def test_one_record_above_the_cap_is_413_without_comparing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    _pair(tmp_path / "runs")

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the runs were loaded")

    monkeypatch.setattr(DiffEngine, "compare", refuse)
    with _client(tmp_path, max_diff_calls=9) as client:
        res = client.get(URL + query, headers=HEADERS)
    assert res.status_code == 413
    detail = res.json()["detail"]
    for part in (
        "10 model-call and tool-call records", "limit of 9 records", "--max-diff-calls",
        ENV_MAX_DIFF_CALLS, "nova diff run-a run-b",
    ):
        assert part in detail


def test_counting_never_follows_a_link(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run")
    target = tmp_path / "elsewhere.jsonl"
    target.write_text(_lines([_model(1)]))
    (cap / "model-calls.jsonl").unlink()
    (cap / "model-calls.jsonl").symlink_to(target)
    with pytest.raises(CapsuleFileError, match="never followed"):
        count_call_records(cap)


def test_a_call_file_that_cannot_be_read_is_still_422(tmp_path: Path) -> None:
    _pair(tmp_path / "runs")
    calls = tmp_path / "runs" / "run-b" / "model-calls.jsonl"
    calls.unlink()
    calls.mkdir()
    with _client(tmp_path) as client:
        res = client.get(URL, headers=HEADERS)
    assert res.status_code == 422, res.text
    assert "cannot compare" in res.json()["detail"]


# ---------- the byte cap ----------


def test_record_bytes_are_those_of_the_two_call_files_only(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run", models='{"a":1}\n', tools="{}\n")
    (cap / "trace.jsonl").write_text("x" * 1000)
    (cap / "outputs").mkdir()
    (cap / "outputs" / "big").write_text("x" * 1000)
    assert call_record_bytes(cap) == 8 + 3
    assert call_record_bytes(tmp_path / "absent") == 0


def test_at_the_byte_cap_the_comparison_is_answered(tmp_path: Path) -> None:
    _pair(tmp_path / "runs")
    size = _record_bytes(tmp_path / "runs")
    with _client(tmp_path, max_diff_bytes=size) as client:
        assert client.get(URL, headers=HEADERS).status_code == 200


def test_one_byte_above_the_cap_is_413_without_comparing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pair(tmp_path / "runs")
    size = _record_bytes(tmp_path / "runs")

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the runs were loaded")

    monkeypatch.setattr(DiffEngine, "compare", refuse)
    with _client(tmp_path, max_diff_bytes=size - 1) as client:
        res = client.get(URL, headers=HEADERS)
    assert res.status_code == 413
    detail = res.json()["detail"]
    for part in (
        f"{size:,} bytes", f"limit of {size - 1:,} bytes", "--max-diff-bytes",
        ENV_MAX_DIFF_BYTES, "nova diff run-a run-b",
    ):
        assert part in detail
    assert "records, above" not in detail


@pytest.mark.parametrize("cap", ["records", "bytes"])
def test_a_file_that_grows_after_the_check_does_not_get_past_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: str
) -> None:
    """A run still being captured: its files are read again, within the same limits."""
    _pair(tmp_path / "runs")  # 10 records
    size = _record_bytes(tmp_path / "runs")
    real = DiffEngine.compare

    def grow_then_compare(self: DiffEngine, a: Path, b: Path, **kwargs: Any) -> Any:
        with (b / "tool-calls.jsonl").open("a") as handle:
            handle.write(_lines([_tool(99)]))
        return real(self, a, b, **kwargs)

    monkeypatch.setattr(DiffEngine, "compare", grow_then_compare)
    kwargs = {"max_diff_calls": 10} if cap == "records" else {"max_diff_bytes": size}
    with _client(tmp_path, **kwargs) as client:
        res = client.get(URL, headers=HEADERS)
    assert res.status_code == 413, res.text
    detail = res.json()["detail"]
    assert cap in detail and "more than" in detail


def test_the_engine_reads_within_limits_and_has_none_by_default(tmp_path: Path) -> None:
    _pair(tmp_path / "runs")
    a, b = tmp_path / "runs" / "run-a", tmp_path / "runs" / "run-b"
    size = _record_bytes(tmp_path / "runs")
    exact = DiffEngine().compare(a, b, limits=ReadLimits(max_records=10, max_bytes=size))
    assert exact == DiffEngine().compare(a, b)
    for limits, measure in (
        (ReadLimits(max_records=9, max_bytes=size), "records"),
        (ReadLimits(max_records=10, max_bytes=size - 1), "bytes"),
    ):
        with pytest.raises(ComparisonTooLargeError) as raised:
            DiffEngine().compare(a, b, limits=limits)
        assert raised.value.measure == measure


def test_one_endless_line_is_counted_in_pieces_and_stops_at_the_byte_cap(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "run", models="x" * 3_000_000 + "\r\n{}\n  \n")
    assert count_call_records(cap) == 2
    with pytest.raises(ComparisonTooLargeError, match="bytes"):
        count_call_records(cap, max_bytes=1_000_000)


def test_nova_diff_has_no_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.cli.main import app as cli

    _pair(tmp_path / "runs")
    monkeypatch.setenv(ENV_MAX_DIFF_CALLS, "1")
    monkeypatch.setenv(ENV_MAX_DIFF_BYTES, "1")
    runs = tmp_path / "runs"
    result = CliRunner().invoke(cli, ["diff", str(runs / "run-a"), str(runs / "run-b")])
    assert result.exit_code == 0, result.output


# ---------- the settings ----------


def test_the_default_caps() -> None:
    assert (DEFAULT_MAX_DIFF_CALLS, max_diff_calls()) == (100_000, 100_000)
    assert (DEFAULT_MAX_DIFF_BYTES, max_diff_bytes()) == (60_000_000, 60_000_000)


def test_a_local_server_has_no_default_cap() -> None:
    assert max_diff_calls(shared=False) is None
    assert max_diff_bytes(shared=False) is None
    assert (max_diff_calls(7, shared=False), max_diff_bytes(8, shared=False)) == (7, 8)


# ---------- which servers get the default caps ----------

#: Ten records in the pair, so one below it is over the (patched) default.
_SMALL_DEFAULT = 9


@pytest.fixture
def small_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(diff_limits, "DEFAULT_MAX_DIFF_CALLS", _SMALL_DEFAULT)
    _pair(tmp_path / "runs")


@pytest.mark.usefixtures("small_default")
@pytest.mark.parametrize("kwargs", [{}, {"loopback_bind": False}])
def test_default_caps_are_on_unless_the_bind_is_known_to_be_loopback(
    tmp_path: Path, kwargs: dict[str, bool]
) -> None:
    with _client(tmp_path, **kwargs) as client:
        assert client.get(URL, headers=HEADERS).status_code == 413


@pytest.mark.usefixtures("small_default")
def test_default_caps_are_off_on_a_loopback_bind(tmp_path: Path) -> None:
    with _client(tmp_path, loopback_bind=True) as client:
        assert client.get(URL, headers=HEADERS).status_code == 200


@pytest.mark.usefixtures("small_default")
@pytest.mark.parametrize("variable", ["NOVA_OIDC_ISSUER", "NOVA_OIDC_CLIENT_ID"])
def test_default_caps_are_on_when_oidc_server_mode_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "configured")
    with _client(tmp_path, loopback_bind=True) as client:
        assert client.get(URL, headers=HEADERS).status_code == 413


@pytest.mark.usefixtures("small_default")
@pytest.mark.parametrize("header", ["x-forwarded-for", "x-forwarded-proto", "forwarded", "via"])
def test_default_caps_are_on_for_a_request_that_came_through_a_proxy(
    tmp_path: Path, header: str
) -> None:
    with _client(tmp_path, loopback_bind=True) as client:
        assert client.get(URL, headers={**HEADERS, header: "x"}).status_code == 413
        # Decided per request: a direct one is still unlimited.
        assert client.get(URL, headers=HEADERS).status_code == 200


@pytest.mark.usefixtures("small_default")
@pytest.mark.parametrize("asked_for", ["127.0.0.1:4321", "nova.example.org"])
def test_default_caps_are_on_when_a_host_is_listed(tmp_path: Path, asked_for: str) -> None:
    """A listed name is one other machines use, so the server is shared."""
    with _client(tmp_path, loopback_bind=True, allowed_hosts=["nova.example.org"]) as client:
        res = client.get(URL, headers={**HEADERS, "host": asked_for})
    assert res.status_code == 413, res.text
    assert "--max-diff-calls" in res.json()["detail"]


@pytest.mark.usefixtures("small_default")
def test_default_caps_are_on_when_a_host_is_listed_in_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVE_ALLOWED_HOSTS", "nova.example.org")
    with _client(tmp_path, loopback_bind=True) as client:
        res = client.get(URL, headers=HEADERS)
    assert res.status_code == 413, res.text


@pytest.mark.parametrize("loopback_bind", [True, False])
@pytest.mark.parametrize(("option", "measure"), [
    ("max_diff_calls", "records"), ("max_diff_bytes", "bytes"),
])
def test_an_explicit_cap_is_honoured_in_both_modes(
    tmp_path: Path, loopback_bind: bool, option: str, measure: str
) -> None:
    _pair(tmp_path / "runs")
    exact = 10 if measure == "records" else _record_bytes(tmp_path / "runs")
    with _client(tmp_path, loopback_bind=loopback_bind, **{option: exact}) as client:
        assert client.get(URL, headers=HEADERS).status_code == 200
    with _client(tmp_path, loopback_bind=loopback_bind, **{option: exact - 1}) as client:
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 413
    assert measure in response.json()["detail"]


@pytest.mark.parametrize("loopback_bind", [True, False])
def test_an_environment_cap_is_honoured_in_both_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback_bind: bool
) -> None:
    _pair(tmp_path / "runs")
    monkeypatch.setenv(ENV_MAX_DIFF_CALLS, "9")
    with _client(tmp_path, loopback_bind=loopback_bind) as client:
        assert client.get(URL, headers=HEADERS).status_code == 413


@pytest.mark.usefixtures("small_default")
def test_one_explicit_cap_on_a_local_server_does_not_turn_the_other_on(tmp_path: Path) -> None:
    size = _record_bytes(tmp_path / "runs")
    with _client(tmp_path, loopback_bind=True, max_diff_bytes=size) as client:
        assert client.get(URL, headers=HEADERS).status_code == 200


def test_the_environment_sets_the_byte_cap_and_an_argument_overrides_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pair(tmp_path / "runs")
    size = _record_bytes(tmp_path / "runs")
    monkeypatch.setenv(ENV_MAX_DIFF_BYTES, str(size - 1))
    with _client(tmp_path) as client:
        assert client.get(URL, headers=HEADERS).status_code == 413
    with _client(tmp_path, max_diff_bytes=size) as client:
        assert client.get(URL, headers=HEADERS).status_code == 200


def test_the_environment_sets_the_cap_and_an_argument_overrides_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pair(tmp_path / "runs")
    monkeypatch.setenv(ENV_MAX_DIFF_CALLS, "9")
    with _client(tmp_path) as client:
        assert client.get(URL, headers=HEADERS).status_code == 413
    with _client(tmp_path, max_diff_calls=10) as client:
        assert client.get(URL, headers=HEADERS).status_code == 200


@pytest.mark.parametrize("raw", ["many", "0", "-5"])
@pytest.mark.parametrize(
    ("env", "read", "default"),
    [
        (ENV_MAX_DIFF_CALLS, max_diff_calls, DEFAULT_MAX_DIFF_CALLS),
        (ENV_MAX_DIFF_BYTES, max_diff_bytes, DEFAULT_MAX_DIFF_BYTES),
    ],
)
def test_an_unusable_environment_value_is_said_and_the_default_used(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    env: str, read: Any, default: int, raw: str,
) -> None:
    monkeypatch.setenv(env, raw)
    with caplog.at_level(logging.WARNING):
        assert read() == default
        # Somebody meant to set a cap, so a local server does not drop to none.
        assert read(shared=False) == default
    assert env in caplog.text


@pytest.mark.parametrize(("bind", "loopback"), [
    ([], True),
    (["--host", "localhost"], True),
    (["--host", "0.0.0.0", "--insecure"], False),
])
def test_nova_serve_passes_the_options_and_the_bind_to_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bind: list[str], loopback: bool
) -> None:
    import uvicorn

    import novafabric.serve.app as serve_app
    from novafabric.cli.main import app as cli

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_TOKEN", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    seen: dict[str, object] = {}
    real = serve_app.create_app

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(serve_app, "create_app", spy)
    args = [
        "serve", "--experimental", "--no-browser", "--port", "4399",
        "--max-diff-calls", "7", "--max-diff-bytes", "8000", *bind,
    ]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert (seen["max_diff_calls"], seen["max_diff_bytes"]) == (7, 8000)
    assert seen["loopback_bind"] is loopback


# ---------- paging the diff ----------


def test_paging_slices_the_pairs_and_keeps_every_count(tmp_path: Path) -> None:
    _pair(tmp_path / "runs", models=5, tools=3)
    with _client(tmp_path) as client:
        whole = client.get(URL, headers=HEADERS).json()
        res = client.get(URL + "&limit=2&offset=1", headers=HEADERS)
    assert res.status_code == 200, res.text
    page = res.json()
    assert page["page"] == {
        "offset": 1, "limit": 2, "totals": {"model_calls": 5, "tool_calls": 3},
    }
    for stream, key in (("model_calls", "model_call_pairs"), ("tool_calls", "tool_call_pairs")):
        assert page["report"][key] == whole["report"][key][1:3]
        assert page["sections"][stream]["pairs"] == whole["sections"][stream]["pairs"][1:3]
        for count in ("aligned", "changed", "added", "removed"):
            assert page["sections"][stream][count] == whole["sections"][stream][count]
    for key in ("summary", "has_changes", "skipped_malformed_lines", "content_not_comparable"):
        assert page[key] == whole[key]
    assert page["report"]["first_divergence"] == whole["report"]["first_divergence"]
    assert "page" not in whole


def test_an_offset_alone_runs_to_the_end_and_past_the_end_is_empty(tmp_path: Path) -> None:
    _pair(tmp_path / "runs", models=5, tools=3)
    with _client(tmp_path) as client:
        rest = client.get(URL + "&offset=4", headers=HEADERS).json()
        beyond = client.get(URL + "&offset=50", headers=HEADERS).json()
    assert len(rest["report"]["model_call_pairs"]) == 1
    assert rest["report"]["tool_call_pairs"] == []
    assert rest["page"]["limit"] is None
    assert beyond["report"]["model_call_pairs"] == []
    assert beyond["page"]["totals"] == {"model_calls": 5, "tool_calls": 3}


@pytest.mark.parametrize("query", ["limit=0", "limit=10001", "offset=-1", "limit=x"])
def test_a_page_outside_the_bounds_is_422(tmp_path: Path, query: str) -> None:
    _pair(tmp_path / "runs")
    with _client(tmp_path) as client:
        assert client.get(f"{URL}&{query}", headers=HEADERS).status_code == 422
        assert client.get(f"/api/runs/run-a?{query}", headers=HEADERS).status_code == 422


# ---------- paging a run ----------

_RECORD_LISTS = (
    "trace", "model_calls", "transport_model_calls", "tool_calls", "lineage", "assets",
)


def test_paging_a_run_slices_its_record_lists(tmp_path: Path) -> None:
    _pair(tmp_path / "runs", models=5, tools=3)
    (tmp_path / "runs" / "run-a" / "trace.jsonl").write_text(_lines([{"n": i} for i in range(4)]))
    with _client(tmp_path) as client:
        whole = client.get("/api/runs/run-a", headers=HEADERS).json()
        res = client.get("/api/runs/run-a?limit=2&offset=2", headers=HEADERS)
    assert res.status_code == 200, res.text
    page = res.json()
    for name in _RECORD_LISTS:
        assert page[name] == whole[name][2:4], name
    assert page["page"] == {
        "offset": 2,
        "limit": 2,
        "totals": {name: len(whole[name]) for name in _RECORD_LISTS},
    }
    assert page["manifest"] == whole["manifest"]
    assert "page" not in whole
