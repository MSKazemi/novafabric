"""The alignment's work limit: exact below it, bounded and marked above it.

``difflib.SequenceMatcher`` costs the square of the call count on sequences with a
few repeated keys (tool names, a polling agent's requests) as soon as the two
sequences differ by one call. Below ``MAX_MATCH_WORK`` the alignment is that
matcher's, unchanged; above it a bounded resynchronising pass pairs the calls and
the report says the alignment is approximate.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.diff import _align
from novafabric.diff._align import align_model_calls, align_tool_calls
from novafabric.diff._engine import DiffEngine
from novafabric.diff._format import format_github_annotations, format_text

NAMES = ("search", "read_file", "run_tests")


def _tools(names: Sequence[str], side: str) -> list[dict[str, Any]]:
    """Tool calls whose arguments differ between the sides, so none match exactly."""
    return [
        {
            "tool_call_id": f"{side}{i}",
            "tool_name": name,
            "arguments": {"path": f"/tmp/{side}/{i}"},
            "status": "success",
        }
        for i, name in enumerate(names)
    ]


def _models(prompts: Sequence[object], side: str) -> list[dict[str, Any]]:
    return [
        {
            "model_call_id": f"{side}{i}",
            "parent_span_id": "root",
            "gen_ai.system": "openai",
            "gen_ai.request.model": "model-x",
            "gen_ai.request.messages": [{"role": "user", "content": str(p)}],
        }
        for i, p in enumerate(prompts)
    ]


def _periodic(n: int) -> list[str]:
    return [NAMES[i % 3] for i in range(n)]


def _ids(pairs: list[tuple[Any, Any]], key: str) -> list[tuple[str | None, str | None]]:
    return [(a and a[key], b and b[key]) for a, b in pairs]


class _Flag:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


@pytest.fixture
def tiny_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send every unequal pair of sequences to the bounded pass."""
    monkeypatch.setattr(_align, "MAX_MATCH_WORK", 0)


# -- below the limit: the matcher's answer, unchanged --------------------------


def _matcher_reference(
    keys_a: list[str], keys_b: list[str], positional: bool
) -> list[tuple[int | None, int | None]]:
    """The pairing by index, from a plain ``SequenceMatcher`` (no work limit)."""
    out: list[tuple[int | None, int | None]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, keys_a, keys_b, autojunk=False).get_opcodes():
        if tag == "equal":
            out += list(zip(range(i1, i2), range(j1, j2), strict=True))
            continue
        paired = min(i2 - i1, j2 - j1) if positional else 0
        out += [(i1 + k, j1 + k) for k in range(paired)]
        out += [(i, None) for i in range(i1 + paired, i2)]
        out += [(None, j) for j in range(j1 + paired, j2)]
    return out


def _by_index(
    pairs: list[tuple[Any, Any]], key: str
) -> list[tuple[int | None, int | None]]:
    return [
        (a if a is None else int(a[key][1:]), b if b is None else int(b[key][1:]))
        for a, b in pairs
    ]


@pytest.mark.parametrize("seed", range(20))
def test_below_the_limit_model_pairs_are_the_matchers(seed: int) -> None:
    rng = random.Random(seed)
    keys_a = [str(rng.randrange(4)) for _ in range(rng.randrange(1, 60))]
    keys_b = [str(rng.randrange(4)) for _ in range(rng.randrange(1, 60))]
    flag = _Flag()
    pairs = align_model_calls(
        _models(keys_a, "a"), _models(keys_b, "b"), on_approximate=flag
    )
    assert _by_index(pairs, "model_call_id") == _matcher_reference(keys_a, keys_b, True)
    assert flag.calls == 0


@pytest.mark.parametrize("seed", range(20))
def test_below_the_limit_tool_pairs_are_unchanged(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(seed)
    a = _tools([rng.choice(NAMES) for _ in range(rng.randrange(1, 60))], "a")
    b = _tools([rng.choice(NAMES) for _ in range(rng.randrange(1, 60))], "b")
    flag = _Flag()
    limited = align_tool_calls(a, b, on_approximate=flag)
    monkeypatch.setattr(_align, "MAX_MATCH_WORK", float("inf"))
    assert limited == align_tool_calls(a, b)
    assert flag.calls == 0


def test_exact_pass_pairs_repeated_calls_in_order() -> None:
    a = [{"tool_call_id": f"a{i}", "tool_name": "poll", "arguments": {}} for i in range(5)]
    b = [{"tool_call_id": f"b{i}", "tool_name": "poll", "arguments": {}} for i in range(4)]
    assert _ids(align_tool_calls(a, b), "tool_call_id") == [
        ("a0", "b0"), ("a1", "b1"), ("a2", "b2"), ("a3", "b3"), ("a4", None),
    ]


# -- above the limit: bounded, complete, marked --------------------------------


def _assert_complete_and_ordered(
    pairs: list[tuple[Any, Any]], a: list[dict], b: list[dict], key: str
) -> None:
    """Every call of both sides appears exactly once."""
    assert sorted(x[key] for x, _ in pairs if x is not None) == sorted(c[key] for c in a)
    assert sorted(y[key] for _, y in pairs if y is not None) == sorted(c[key] for c in b)


@pytest.mark.parametrize(
    ("edit", "added", "removed"),
    [
        (lambda n: n[:150] + n[151:], 0, 1),
        (lambda n: n[:150] + ["other"] + n[150:], 1, 0),
        (lambda n: n[:150] + ["other"] + n[151:], 1, 1),
        # A block far larger than the resynchronising window.
        (lambda n: n[:150] + ["other"] * 2000 + n[150:], 2000, 0),
        (lambda n: n[:100], 0, 200),
        (lambda n: ["other"] * 3 + n, 3, 0),
    ],
    ids=["dropped", "inserted", "renamed", "large-insert", "truncated-run", "prefixed"],
)
def test_over_the_limit_tool_calls_resynchronise(
    tiny_limit: None,
    edit: Callable[[list[str]], list[str]],
    added: int,
    removed: int,
) -> None:
    names = _periodic(300)
    a, b = _tools(names, "a"), _tools(edit(list(names)), "b")
    flag = _Flag()
    pairs = align_tool_calls(a, b, on_approximate=flag)
    assert flag.calls == 1
    _assert_complete_and_ordered(pairs, a, b, "tool_call_id")
    assert sum(1 for x, _ in pairs if x is None) == added
    assert sum(1 for _, y in pairs if y is None) == removed
    assert all(x["tool_name"] == y["tool_name"] for x, y in pairs if x and y)


@pytest.mark.parametrize("seed", range(20))
def test_over_the_limit_every_call_appears_once(tiny_limit: None, seed: int) -> None:
    rng = random.Random(seed)
    a = _tools([rng.choice(NAMES) for _ in range(rng.randrange(0, 700))], "a")
    b = _tools([rng.choice(NAMES) for _ in range(rng.randrange(0, 700))], "b")
    pairs = align_tool_calls(a, b)
    _assert_complete_and_ordered(pairs, a, b, "tool_call_id")
    assert all(x["tool_name"] == y["tool_name"] for x, y in pairs if x and y)


def test_over_the_limit_model_calls_keep_changed_requests_paired(tiny_limit: None) -> None:
    prompts: list[object] = list(range(1000))
    changed = [p if i % 100 != 50 else -i for i, p in enumerate(prompts)]
    flag = _Flag()
    pairs = align_model_calls(
        _models(prompts, "a"), _models(changed, "b"), on_approximate=flag
    )
    assert flag.calls == 1
    assert _by_index(pairs, "model_call_id") == [(i, i) for i in range(1000)]


def test_over_the_limit_a_short_distant_coincidence_is_not_jumped_to(
    tiny_limit: None,
) -> None:
    """Three requests of A reappear at the end of B: that is not "back in step".

    Jumping there would report every call in between as added, and every later
    call of A as removed, instead of the changed pairs they are.
    """
    a = [f"a{i}" for i in range(900)]
    b = [f"b{i}" for i in range(897)] + a[100:103]
    pairs = align_model_calls(_models(a, "a"), _models(b, "b"))
    assert _by_index(pairs, "model_call_id") == [(i, i) for i in range(900)]


def test_over_the_limit_unrelated_runs_pair_by_position(tiny_limit: None) -> None:
    pairs = align_model_calls(
        _models([f"a{i}" for i in range(900)], "a"),
        _models([f"b{i}" for i in range(700)], "b"),
    )
    assert _by_index(pairs, "model_call_id") == (
        [(i, i) for i in range(700)] + [(i, None) for i in range(700, 900)]
    )


def test_equal_sequences_are_never_approximate(tiny_limit: None) -> None:
    flag = _Flag()
    names = _periodic(100)
    align_tool_calls(_tools(names, "a"), _tools(names, "b"), on_approximate=flag)
    assert flag.calls == 0


def test_the_default_limit_bounds_a_long_run_that_differs_by_one_call() -> None:
    """20,000 calls took about half a minute before the limit."""
    names = _periodic(20_000)
    flag = _Flag()
    pairs = align_tool_calls(
        _tools(names, "a"), _tools(names[:9_000] + names[9_001:], "b"), on_approximate=flag
    )
    assert flag.calls == 1
    assert [p for p in _ids(pairs, "tool_call_id") if None in p] == [("a9000", None)]


# -- the marker on the report and on every surface -----------------------------


def _capsule(root: Path, run_id: str, names: Sequence[str], side: str) -> Path:
    cap = root / run_id
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": run_id, "status": "success"}))
    (cap / "tool-calls.jsonl").write_text(
        "".join(json.dumps(c) + "\n" for c in _tools(names, side))
    )
    return cap


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    names = _periodic(60)
    return (
        _capsule(tmp_path, "run-a", names, "a"),
        _capsule(tmp_path, "run-b", names[:30] + names[31:], "b"),
    )


def test_exact_report_has_no_marker(pair: tuple[Path, Path]) -> None:
    report = DiffEngine().compare(*pair)
    assert report.approximate_alignment == []
    document = report.as_dict()
    assert "approximate_alignment" not in document
    assert "approximate_alignment" not in document["first_divergence"]
    assert "approximate" not in format_text(report).lower()
    assert "approximate" not in format_github_annotations(report).lower()


def test_approximate_report_is_marked(tiny_limit: None, pair: tuple[Path, Path]) -> None:
    report = DiffEngine().compare(*pair)
    assert report.approximate_alignment == ["tool_calls"]
    document = report.as_dict()
    assert document["approximate_alignment"] == ["tool_calls"]
    assert document["first_divergence"]["approximate_alignment"] is True
    text = format_text(report)
    assert "Alignment approximate (tool calls)" in text
    assert "from an approximate alignment" in text
    assert "::warning title=NovaFabric Diff::Alignment approximate" in (
        format_github_annotations(report)
    )


@pytest.mark.parametrize("fmt", ["text", "json", "github-annotation"])
def test_cli_says_the_alignment_is_approximate(
    tiny_limit: None, pair: tuple[Path, Path], fmt: str
) -> None:
    result = CliRunner().invoke(
        app,
        ["diff", str(pair[0]), str(pair[1]), "--output-format", fmt,
         "--assert-no-regressions"],
    )
    # The runs differ, approximate or not: the gate's verdict does not change.
    assert result.exit_code == 1
    assert "warning: alignment approximate (tool calls)" in result.stderr.lower()
    if fmt == "json":
        assert json.loads(result.stdout)["approximate_alignment"] == ["tool_calls"]
    else:
        assert "Alignment approximate" in result.stdout


@pytest.mark.parametrize("query", ["", "&limit=5"])
def test_api_says_the_alignment_is_approximate(
    tiny_limit: None, pair: tuple[Path, Path], query: str
) -> None:
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    app_ = create_app(
        token="t" * 32,
        capsule_dir=pair[0].parent,
        db_path=pair[0].parent / "registry.db",
        static_dir=None,
    )
    with TestClient(app_) as client:
        response = client.get(
            f"/api/diff?run_a=run-a&run_b=run-b{query}",
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {'t' * 32}"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["approximate_alignment"] == ["tool_calls"]
    assert body["report"]["approximate_alignment"] == ["tool_calls"]
    assert body["report"]["first_divergence"]["approximate_alignment"] is True
