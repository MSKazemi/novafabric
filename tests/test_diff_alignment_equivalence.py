"""Below the work limit the alignment is exactly the previous one.

``OLD ALIGNER`` below is a verbatim copy of ``novafabric/diff/_align.py`` as it
was before the work limit. Every case compares the current aligner with it, pair
by pair and by the identity of the calls: hand-made golden capsules, seeded random
cases, and whole reports produced by the engine with either aligner. The random
cases come from fixed seeds, so a failure names a seed that reproduces it.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from collections.abc import Callable, Hashable
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.diff import _align, _engine
from novafabric.diff._format import format_github_annotations, format_text

Call = dict[str, Any]
Pair = tuple[Call | None, Call | None]

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOLDEN = FIXTURES / "golden-capsule" / "v0.109.0-evidence-lab"
PINS = FIXTURES / "diff-legacy-pin"
#: Every fixture capsule that has a call record file.
CAPSULES = (
    GOLDEN / "corrected",
    GOLDEN / "unsafe",
    FIXTURES / "pre-adr0305-double-record",
    FIXTURES / "streamed-replay",
)


# -- OLD ALIGNER: verbatim copy, do not edit ----------------------------------


def _arg_hash(arguments: Any) -> str:
    if not isinstance(arguments, dict):
        arguments = {}
    return hashlib.sha256(json.dumps(arguments, sort_keys=True).encode()).hexdigest()[:16]


def _request_key(call: Call) -> str:
    request = {
        "system": call.get("gen_ai.system"),
        "model": call.get("gen_ai.request.model"),
        "messages": call.get("gen_ai.request.messages"),
    }
    return hashlib.sha256(
        json.dumps(request, sort_keys=True, default=str).encode()
    ).hexdigest()


def _tool_key(call: Call) -> tuple[str, str]:
    return (str(call.get("tool_name", "")), _arg_hash(call.get("arguments", {})))


def _sequence_align(
    calls_a: list[Call],
    calls_b: list[Call],
    anchor_key: Callable[[Call], Hashable],
    gap: Callable[[list[Call], list[Call]], list[Pair]],
) -> list[Pair]:
    """Anchor on equal keys (LCS), then resolve each gap between anchors with ``gap``."""
    keys_a = [anchor_key(c) for c in calls_a]
    keys_b = [anchor_key(c) for c in calls_b]
    if keys_a == keys_b:
        # The matcher's own answer (one "equal" block), without its cost: with a
        # few repeated keys, such as tool names, it grows with the square of the
        # number of calls.
        return list(zip(calls_a, calls_b, strict=True))
    pairs: list[Pair] = []
    matcher = SequenceMatcher(None, keys_a, keys_b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            pairs.extend(zip(calls_a[i1:i2], calls_b[j1:j2], strict=True))
        else:
            pairs.extend(gap(calls_a[i1:i2], calls_b[j1:j2]))
    return pairs


def _positional_gap(gap_a: list[Call], gap_b: list[Call]) -> list[Pair]:
    pairs: list[Pair] = list(zip(gap_a, gap_b, strict=False))
    pairs.extend((a, None) for a in gap_a[len(gap_b):])
    pairs.extend((None, b) for b in gap_b[len(gap_a):])
    return pairs


def _same_tool_gap(gap_a: list[Call], gap_b: list[Call]) -> list[Pair]:
    # Within a gap, pair by position only where the tool name agrees.
    return _sequence_align(
        gap_a,
        gap_b,
        lambda c: str(c.get("tool_name", "")),
        lambda ga, gb: [(a, None) for a in ga] + [(None, b) for b in gb],
    )


def align_model_calls(
    calls_a: list[Call],
    calls_b: list[Call],
) -> list[Pair]:
    """Align model calls by span_id first, then by sequence position."""
    spans_a = Counter(c.get("parent_span_id") or "" for c in calls_a)
    spans_b = Counter(c.get("parent_span_id") or "" for c in calls_b)
    unique = {s for s in spans_a if s and spans_a[s] == 1 and spans_b.get(s) == 1}

    b_by_span = {c.get("parent_span_id"): c for c in calls_b if c.get("parent_span_id") in unique}
    span_pairs: list[Pair] = [
        (a, b_by_span[a.get("parent_span_id")])
        for a in calls_a
        if a.get("parent_span_id") in unique
    ]
    rest_a = [c for c in calls_a if c.get("parent_span_id") not in unique]
    rest_b = [c for c in calls_b if c.get("parent_span_id") not in unique]
    return span_pairs + _sequence_align(rest_a, rest_b, _request_key, _positional_gap)


def align_tool_calls(
    calls_a: list[Call],
    calls_b: list[Call],
) -> list[Pair]:
    """Align tool calls by (tool_name, arg_hash), then sequence position.

    The exact pass ignores order -- parallel tool calls may finish in a different
    order on every run -- and uses each B call at most once. Only the calls left
    over pair by position, and only with a call of the same tool name.
    """
    unused_b: dict[tuple[str, str], list[int]] = {}
    for j, b in enumerate(calls_b):
        unused_b.setdefault(_tool_key(b), []).append(j)

    exact: dict[int, int] = {}
    for i, a in enumerate(calls_a):
        slots = unused_b.get(_tool_key(a))
        if slots:
            exact[i] = slots.pop(0)

    used_b = set(exact.values())
    rest_a = [a for i, a in enumerate(calls_a) if i not in exact]
    rest_b = [b for j, b in enumerate(calls_b) if j not in used_b]
    rest_pairs = _same_tool_gap(rest_a, rest_b)
    rest_by_a = {id(a): b for a, b in rest_pairs if a is not None}

    pairs: list[Pair] = []
    for i, a in enumerate(calls_a):
        pairs.append((a, calls_b[exact[i]] if i in exact else rest_by_a.get(id(a))))
    pairs.extend((None, b) for a, b in rest_pairs if a is None)
    return pairs


# -- end of the old aligner ----------------------------------------------------

_old_model_calls = align_model_calls
_old_tool_calls = align_tool_calls


def _indices(pairs: list[Pair], a: list[Call], b: list[Call]) -> list[tuple[int | None, int | None]]:
    """Pairs as positions, by object identity: two equal records stay distinct."""
    in_a = {id(call): i for i, call in enumerate(a)}
    in_b = {id(call): j for j, call in enumerate(b)}
    return [
        (None if x is None else in_a[id(x)], None if y is None else in_b[id(y)]) for x, y in pairs
    ]


def _approximate() -> None:
    raise AssertionError("the case reached the work limit, so it proves nothing about exactness")


def _assert_same_pairing(kind: str, a: list[Call], b: list[Call], case: object) -> list[Pair]:
    old = {"model": _old_model_calls, "tool": _old_tool_calls}[kind](a, b)
    new = {"model": _align.align_model_calls, "tool": _align.align_tool_calls}[kind](
        a, b, on_approximate=_approximate
    )
    assert _indices(new, a, b) == _indices(old, a, b), f"{kind} pairing differs, case {case}"
    return old


# -- random cases --------------------------------------------------------------


def _tool_call(rng: random.Random, names: int, arguments: int) -> Call:
    call: Call = {"tool_name": f"tool-{rng.randrange(names)}"}
    if rng.random() < 0.9:
        call["arguments"] = {"q": rng.randrange(arguments)}
    if rng.random() < 0.5:
        call["result"] = rng.randrange(3)
    return call


def _model_call(rng: random.Random, prompts: int, spans: int) -> Call:
    call: Call = {
        "gen_ai.system": rng.choice(["openai", "openai", "openai", "other"]),
        "gen_ai.request.model": rng.choice(["m1", "m1", "m1", "m2"]),
        "gen_ai.request.messages": [{"role": "user", "content": str(rng.randrange(prompts))}],
    }
    roll = rng.random()
    if roll < 0.7:
        call["parent_span_id"] = "root"
    elif roll < 0.95:
        # Unique on one or both sides, or repeated: every branch of the span pass.
        call["parent_span_id"] = f"span-{rng.randrange(spans)}"
    return call


def _variant(rng: random.Random, calls: list[Call], make: Callable[[], Call]) -> list[Call]:
    """A second run: unrelated, or the first one with a few edits."""
    if rng.random() < 0.25:
        return [make() for _ in range(rng.randrange(0, len(calls) + 8))]
    out = [dict(call) for call in calls]
    for _ in range(rng.randrange(0, 6)):
        edit = rng.choice(["drop", "insert", "replace", "swap", "block"])
        at = rng.randrange(len(out) + 1)
        if edit == "insert":
            out.insert(at, make())
        elif edit == "block":
            start = rng.randrange(len(out) + 1)
            out[at:at] = [dict(call) for call in out[start : start + rng.randrange(8)]]
        elif out:
            at %= len(out)
            if edit == "drop":
                del out[at]
            elif edit == "replace":
                out[at] = make()
            else:
                other = rng.randrange(len(out))
                out[at], out[other] = out[other], out[at]
    return out


def _random_case(kind: str, rng: random.Random, length: int) -> tuple[list[Call], list[Call]]:
    if kind == "tool":
        names, pool = rng.randrange(1, 5), rng.randrange(1, length + 2)

        def make() -> Call:
            return _tool_call(rng, names, pool)

    else:
        prompts, spans = rng.randrange(1, length + 2), rng.randrange(1, length + 2)

        def make() -> Call:
            return _model_call(rng, prompts, spans)

    a = [make() for _ in range(length)]
    return a, _variant(rng, a, make)


@pytest.mark.parametrize("batch", range(10))
@pytest.mark.parametrize("kind", ["model", "tool"])
def test_random_small_cases_pair_as_before(kind: str, batch: int) -> None:
    unmatched = crossed = 0
    for seed in range(batch * 200, (batch + 1) * 200):
        rng = random.Random(seed)
        a, b = _random_case(kind, rng, rng.randrange(0, 40))
        indices = _indices(_assert_same_pairing(kind, a, b, seed), a, b)
        unmatched += any(None in pair for pair in indices)
        crossed += any(None not in pair and pair[0] != pair[1] for pair in indices)
    # The cases must exercise more than "everything pairs with itself".
    assert unmatched > 50 and crossed > 50


@pytest.mark.parametrize("seed", range(30))
@pytest.mark.parametrize("kind", ["model", "tool"])
def test_random_longer_cases_pair_as_before(kind: str, seed: int) -> None:
    rng = random.Random(10_000 + seed)
    a, b = _random_case(kind, rng, rng.randrange(200, 900))
    _assert_same_pairing(kind, a, b, seed)


@pytest.mark.parametrize("shape", ["three-names", "one-name", "random-names"])
def test_cases_close_to_the_work_limit_pair_as_before(shape: str) -> None:
    """A few thousand calls of a few names, one dropped: exact, and still the old answer."""
    n = {"three-names": 5_500, "one-name": 4_000, "random-names": 5_500}[shape]
    rng = random.Random(1)
    names = {
        "three-names": [f"tool-{i % 3}" for i in range(n)],
        "one-name": ["tool-0"] * n,
        "random-names": [f"tool-{rng.randrange(3)}" for _ in range(n)],
    }[shape]
    a = [{"tool_name": name, "arguments": {"p": f"a{i}"}} for i, name in enumerate(names)]
    b = [{"tool_name": name, "arguments": {"p": f"b{i}"}} for i, name in enumerate(names)]
    del b[n // 2]
    _assert_same_pairing("tool", a, b, shape)


# -- whole reports -------------------------------------------------------------


def _reports(
    monkeypatch: pytest.MonkeyPatch, cap_a: Path, cap_b: Path
) -> tuple[list[str], list[str]]:
    """``(before, now)``: every rendering of the engine's report with either aligner."""

    def render() -> list[str]:
        report = _engine.DiffEngine().compare(cap_a, cap_b)
        return [
            json.dumps(report.as_dict(), indent=2),
            format_text(report),
            format_github_annotations(report),
        ]

    now = render()
    with monkeypatch.context() as patched:
        patched.setattr(_engine, "align_model_calls", lambda a, b, **_: _old_model_calls(a, b))
        patched.setattr(_engine, "align_tool_calls", lambda a, b, **_: _old_tool_calls(a, b))
        before = render()
    return before, now


@pytest.mark.parametrize("b", CAPSULES, ids=lambda p: p.name)
@pytest.mark.parametrize("a", CAPSULES, ids=lambda p: p.name)
def test_fixture_capsules_report_as_before(
    monkeypatch: pytest.MonkeyPatch, a: Path, b: Path
) -> None:
    before, now = _reports(monkeypatch, a, b)
    assert now == before


@pytest.mark.parametrize(
    ("a", "b"), [("corrected", "unsafe"), ("unsafe", "corrected"), ("corrected", "corrected")]
)
def test_golden_report_pins_match_the_old_and_the_current_aligner(
    monkeypatch: pytest.MonkeyPatch, a: str, b: str
) -> None:
    pin = json.loads((PINS / f"{a}-{b}.json").read_text())
    before, now = _reports(monkeypatch, GOLDEN / a, GOLDEN / b)
    assert json.loads(before[0]) == pin
    assert json.loads(now[0]) == pin


def _capsule(root: Path, model: list[Call], tool: list[Call]) -> Path:
    root.mkdir()
    (root / "capsule.yaml").write_text(yaml.safe_dump({"run_id": root.name}))
    for filename, id_key, calls in (
        ("model-calls.jsonl", "model_call_id", model),
        ("tool-calls.jsonl", "tool_call_id", tool),
    ):
        (root / filename).write_text(
            "".join(
                json.dumps({id_key: f"{root.name}-{i}", **call}) + "\n"
                for i, call in enumerate(calls)
            )
        )
    return root


@pytest.mark.parametrize("seed", range(100))
def test_random_capsules_report_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, seed: int
) -> None:
    rng = random.Random(20_000 + seed)
    model_a, model_b = _random_case("model", rng, rng.randrange(0, 25))
    tool_a, tool_b = _random_case("tool", rng, rng.randrange(0, 25))
    before, now = _reports(
        monkeypatch,
        _capsule(tmp_path / "run-a", model_a, tool_a),
        _capsule(tmp_path / "run-b", model_b, tool_b),
    )
    assert now == before
