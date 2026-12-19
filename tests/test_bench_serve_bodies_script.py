"""``scripts/bench_serve_bodies.py`` measures a real ``nova serve`` process."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

pytest.importorskip("uvicorn")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_serve_bodies.py"
MIB = 1024 * 1024


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_serve_bodies", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_without_a_budget_every_body_is_served() -> None:
    result = _bench().measure(3, 4 * MIB, budget=0)

    assert (result["served"], result["refused_503"], result["other"]) == (3, 0, 0)
    assert result["peak_rss_mb"] >= result["idle_rss_mb"] > 0


def test_a_budget_turns_the_bodies_beyond_it_away_with_503() -> None:
    result = _bench().measure(3, 4 * MIB, budget=4 * MIB)

    assert result["other"] == 0
    assert result["served"] >= 1 and result["refused_503"] >= 1
    assert result["served"] + result["refused_503"] == 3


def test_a_body_no_larger_than_one_piece_is_refused_as_a_request() -> None:
    with pytest.raises(ValueError):
        _bench().measure(1, MIB)


@pytest.mark.parametrize(
    "argv",
    [
        ["--clients", "0"],
        ["--body-mib", "1"],
        ["--budget", "-1"],
        ["--clients", "many"],
        ["--no-such-flag"],
    ],
)
def test_unusable_arguments_are_refused_before_a_server_starts(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        _bench().main(argv)

    assert refused.value.code == 2


def test_the_flags_are_documented_in_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as shown:
        _bench().main(["--help"])
    help_text = capsys.readouterr().out

    assert shown.value.code == 0
    for flag in ("--clients", "--body-mib", "--budget"):
        assert flag in help_text
    assert "NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES" in help_text


def _depth(value: object) -> int:
    """How many arrays deep the deepest one lies, counted without recursion."""
    deepest, stack = 0, [(value, 0)]
    while stack:
        item, level = stack.pop()
        if isinstance(item, list):
            deepest = max(deepest, level + 1)
            stack.extend((child, level + 1) for child in item)
        elif isinstance(item, dict):
            stack.extend((child, level) for child in item.values())
    return deepest


@pytest.mark.parametrize("size", [4 * MIB, 16 * MIB])
def test_the_nested_body_is_valid_json_of_the_stated_size_and_depth(size: int) -> None:
    import json  # noqa: PLC0415

    bench = _bench()
    body = bench._body(size, "nested")
    document = json.loads(body)

    assert len(body) == size <= 16 * MIB
    assert document["q"] == json.loads(bench._body(size, "padding"))["q"]
    assert _depth(document["pad"]) == bench.NESTING_DEPTH + 1


def test_the_nested_body_holds_far_more_values_than_the_padding_one() -> None:
    import json  # noqa: PLC0415

    bench = _bench()
    inner = json.loads(bench._body(MIB, "nested"))["pad"]
    for _ in range(bench.NESTING_DEPTH - 1):
        inner = inner[0]

    assert len(inner) > MIB // 4  # one empty array per three bytes, about


def test_the_padding_body_is_the_query_padded_to_the_size() -> None:
    import json  # noqa: PLC0415

    body = _bench()._body(MIB, "padding")

    assert len(body) == MIB and set(json.loads(body)) == {"q"}


def test_an_unknown_or_too_small_content_is_refused() -> None:
    bench = _bench()

    with pytest.raises(ValueError):
        bench._body(MIB, "random")
    with pytest.raises(ValueError):
        bench._body(100, "nested")
    with pytest.raises(ValueError):
        bench.measure(1, 2 * MIB, content="random")


def test_the_content_flag_is_documented_and_checked(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as bad:
        _bench().main(["--content", "random"])
    assert bad.value.code == 2
    capsys.readouterr()
    with pytest.raises(SystemExit):
        _bench().main(["--help"])
    assert "--content" in capsys.readouterr().out


def test_a_nested_body_is_served_by_a_real_server_in_a_small_smoke() -> None:
    result = _bench().measure(1, 2 * MIB, budget=0, content="nested")

    assert (result["served"], result["refused_503"], result["other"]) == (1, 0, 0)
    assert result["content"] == "nested"
