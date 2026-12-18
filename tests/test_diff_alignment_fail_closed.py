"""An approximate alignment never passes two differing runs.

Every case here sends the alignment over its work limit (``MAX_MATCH_WORK`` is set
to 0) and checks that the report really is approximate.

A changed or reordered reply does not send its own stream there: equal request
sequences are answered exactly. So each pair of runs also holds a **forcing
couple**, two calls whose requests differ only as ``1`` and ``1.0``, in the
opposite order in run B. The aligner tells them apart and so reaches the bounded
pass; the engine compares their records as equal and reports nothing for them.
Whatever change a case reports is therefore the change it made.

The couple on its own is the one way found for an approximate comparison to list
no change at all, and withheld content gives another. Neither may read as "no
differences": both are incomplete.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.diff import DiffEngine, _align
from novafabric.diff._format import NO_DIFF_INCOMPLETE
from novafabric.serve.app import create_app

Call = dict[str, Any]
Run = tuple[list[Call], list[Call]]  # model calls, tool calls

SEEDS = 25
TOKEN = "t" * 32
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def over_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_align, "MAX_MATCH_WORK", 0)


def _model(prompt: str, reply: str = "ok", number: float = 0) -> Call:
    return {
        "parent_span_id": "root",
        "gen_ai.system": "openai",
        "gen_ai.request.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": prompt, "n": number}],
        "gen_ai.response.choices": [{"index": 0, "message": {"content": reply}}],
    }


def _tool(name: str, query: str, result: str = "ok", number: float = 0) -> Call:
    return {
        "tool_name": name,
        "arguments": {"q": query, "n": number},
        "result": result,
        "status": "success",
    }


def _runs(rng: random.Random) -> tuple[Run, Run, int]:
    """Two equal runs apart from the forcing couple, and where the couple starts."""
    length = rng.randrange(3, 30)
    at = rng.randrange(length + 1)
    models = [_model(f"prompt-{i}", f"reply-{i}") for i in range(length)]
    tools = [_tool(f"tool-{rng.randrange(3)}", f"q{i}", f"r{i}") for i in range(length)]
    one, other = _model("forcing", number=1), _model("forcing", number=1.0)
    a = (models[:at] + [one, other] + models[at:], list(tools))
    b = (models[:at] + [other, one] + models[at:], list(tools))
    return a, b, at


def _somewhere(rng: random.Random, calls: list[Call], couple: int | None) -> int:
    """An index that is not one of the two calls of the forcing couple."""
    return rng.choice(
        [i for i in range(len(calls)) if couple is None or i not in (couple, couple + 1)]
    )


# Each mutation edits run B's stream (and, for a reorder, run A's) and returns
# the flag the report must put on at least one pair of that stream.


def _changed_reply(rng: random.Random, a: list[Call], b: list[Call], couple: int | None) -> str:
    at = _somewhere(rng, b, couple)
    if "tool_name" in b[at]:
        b[at] = {**b[at], "result": "changed"}
    else:
        b[at] = {**b[at], "gen_ai.response.choices": [{"message": {"content": "changed"}}]}
    return "changed"


def _reordered_replies(
    rng: random.Random, a: list[Call], b: list[Call], couple: int | None
) -> str:
    """The same request twice with two replies, which run B got the other way round."""
    if couple is None:
        first, second = _tool("tool-0", "same", "first"), _tool("tool-0", "same", "second")
    else:
        first, second = _model("same", "first"), _model("same", "second")
    positions = sorted(
        rng.sample(
            [i for i in range(len(a) + 1) if couple is None or i != couple + 1], 2
        )
    )
    for calls, pair in ((a, (first, second)), (b, (second, first))):
        calls.insert(positions[1], pair[1])
        calls.insert(positions[0], pair[0])
    return "changed"


def _added_call(rng: random.Random, a: list[Call], b: list[Call], couple: int | None) -> str:
    at = rng.choice([i for i in range(len(b) + 1) if couple is None or i != couple + 1])
    b.insert(at, _tool("tool-new", "new") if couple is None else _model("new"))
    return "added"


def _removed_call(rng: random.Random, a: list[Call], b: list[Call], couple: int | None) -> str:
    del b[_somewhere(rng, b, couple)]
    return "removed"


MUTATIONS = {
    "changed-reply": _changed_reply,
    "reordered-replies": _reordered_replies,
    "added-call": _added_call,
    "removed-call": _removed_call,
}


def _capsule(root: Path, run: Run) -> Path:
    root.mkdir()
    (root / "capsule.yaml").write_text(yaml.safe_dump({"run_id": root.name}))
    for filename, id_key, calls in zip(
        ("model-calls.jsonl", "tool-calls.jsonl"),
        ("model_call_id", "tool_call_id"),
        run,
        strict=True,
    ):
        (root / filename).write_text(
            "".join(
                json.dumps({id_key: f"{root.name}-{i}", **call}) + "\n"
                for i, call in enumerate(calls)
            )
        )
    return root


def _client(root: Path) -> TestClient:
    return TestClient(
        create_app(token=TOKEN, capsule_dir=root, db_path=root / "registry.db", static_dir=None)
    )


def _cli(a: Path, b: Path, fmt: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(
        app, ["diff", str(a), str(b), "--assert-no-regressions", "--output-format", fmt]
    )
    return result.exit_code, result.stdout, result.stderr


@pytest.mark.parametrize("mutation", MUTATIONS)
@pytest.mark.parametrize("stream", ["model_calls", "tool_calls"])
def test_differing_runs_fail_the_gate_and_say_approximate(
    tmp_path: Path, stream: str, mutation: str
) -> None:
    mutate: Callable[..., str] = MUTATIONS[mutation]
    with _client(tmp_path) as client:
        for seed in range(SEEDS):
            case = f"{stream}/{mutation} seed {seed}"
            rng = random.Random(seed)
            a, b, couple = _runs(rng)
            expected = [stream if mutation in ("added-call", "removed-call") else "model_calls"]
            if stream == "model_calls":
                flag = mutate(rng, a[0], b[0], couple)
            else:
                if mutation in ("added-call", "removed-call"):
                    # A couple of its own, so that the tool stream is over the limit too.
                    a[1].insert(0, _tool("tool-couple", "c", number=1))
                    b[1].insert(0, _tool("tool-couple", "c", number=1.0))
                    at = rng.randrange(1, len(b[1]))
                    if mutation == "added-call":
                        b[1].insert(at, _tool("tool-new", "new"))
                        flag = "added"
                    else:
                        del b[1][at]
                        flag = "removed"
                    expected = ["model_calls", "tool_calls"]
                else:
                    flag = mutate(rng, a[1], b[1], None)
            cap_a = _capsule(tmp_path / f"a{seed}", a)
            cap_b = _capsule(tmp_path / f"b{seed}", b)

            report = DiffEngine().compare(cap_a, cap_b)
            assert set(expected) <= set(report.approximate_alignment), case
            assert report.has_changes, case
            pairs = report.model_call_pairs if stream == "model_calls" else report.tool_call_pairs
            assert any(pair.get(flag) for pair in pairs), case

            code, text, _ = _cli(cap_a, cap_b, "text")
            assert code == 1, case
            assert "Alignment approximate" in text, case
            assert "No differences" not in text, case

            code, document, _ = _cli(cap_a, cap_b, "json")
            assert code == 1, case
            assert json.loads(document)["approximate_alignment"], case
            assert json.loads(document)["has_changes"] is True, case
            assert "comparison_incomplete" not in json.loads(document), case

            body = client.get(f"/api/diff?run_a=a{seed}&run_b=b{seed}", headers=HEADERS).json()
            assert body["has_changes"] is True, case
            assert body["approximate_alignment"], case


# -- approximate, and nothing listed -------------------------------------------


def test_requests_differing_only_as_1_and_1_0_in_opposite_order_never_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: run B made the two calls the other way round.

    Aligned exactly, that is one added and one removed call. Over the limit the
    bounded pass pairs them by position, where the engine compares ``1`` and
    ``1.0`` as equal, so nothing is listed. It must not read as "no changes".
    """
    one, other = _model("same", number=1), _model("same", number=1.0)
    cap_a = _capsule(tmp_path / "a", ([one, other], []))
    cap_b = _capsule(tmp_path / "b", ([other, one], []))

    monkeypatch.setattr(_align, "MAX_MATCH_WORK", float("inf"))
    exact = DiffEngine().compare(cap_a, cap_b)
    assert (exact.added_count, exact.removed_count) == (1, 1)
    assert _cli(cap_a, cap_b, "text")[0] == 1

    monkeypatch.setattr(_align, "MAX_MATCH_WORK", 0)
    code, text, err = _cli(cap_a, cap_b, "text")
    assert code == 2
    assert NO_DIFF_INCOMPLETE in text
    assert "No differences found." not in text
    assert "cannot compare" in err
    code, document, _ = _cli(cap_a, cap_b, "json")
    assert code == 2
    assert json.loads(document)["comparison_incomplete"] is True
    with _client(tmp_path) as client:
        body = client.get("/api/diff?run_a=a&run_b=b", headers=HEADERS).json()
    assert body["comparison_incomplete"] is True


def _withheld_runs() -> tuple[Run, Run]:
    """A withheld record and a stored one, swapped: not comparable either way."""
    withheld = {
        "parent_span_id": "root",
        "gen_ai.system": "openai",
        "gen_ai.request.model": "m",
        "otlp.content_withheld": {
            "messages": {"digest": {"key_id": "0123456789ABCDEF", "digest": "A" * 64}}
        },
    }
    stored = _model("stored")
    return ([withheld, stored], []), ([stored, withheld], [])


def _couple_runs(seed: int) -> tuple[Run, Run]:
    a, b, _ = _runs(random.Random(seed))
    return a, b


@pytest.mark.parametrize(
    "runs",
    [*(_couple_runs(seed) for seed in range(SEEDS)), _withheld_runs()],
    ids=[*(f"couple-{seed}" for seed in range(SEEDS)), "withheld-swapped"],
)
def test_approximate_with_nothing_listed_is_incomplete(
    tmp_path: Path, runs: tuple[Run, Run]
) -> None:
    cap_a, cap_b = _capsule(tmp_path / "a", runs[0]), _capsule(tmp_path / "b", runs[1])

    report = DiffEngine().compare(cap_a, cap_b)
    assert report.approximate_alignment == ["model_calls"]
    assert not report.has_changes
    assert not report.is_complete

    for fmt in ("text", "github-annotation"):
        code, out, err = _cli(cap_a, cap_b, fmt)
        assert code == 2, out
        assert NO_DIFF_INCOMPLETE in out
        assert "No differences found." not in out
        assert "Alignment approximate" in out
        assert "cannot compare" in err and "approximate" in err
        assert "malformed" not in err

    code, document, _ = _cli(cap_a, cap_b, "json")
    assert code == 2
    assert json.loads(document)["approximate_alignment"] == ["model_calls"]
    assert json.loads(document)["comparison_incomplete"] is True

    with _client(tmp_path) as client:
        body = client.get("/api/diff?run_a=a&run_b=b", headers=HEADERS).json()
    assert body["approximate_alignment"] == ["model_calls"]
    assert body["comparison_incomplete"] is True


def test_an_exact_comparison_with_nothing_listed_is_still_complete(tmp_path: Path) -> None:
    run: Run = ([_model("p")], [_tool("t", "q")])
    cap_a, cap_b = _capsule(tmp_path / "a", run), _capsule(tmp_path / "b", run)
    report = DiffEngine().compare(cap_a, cap_b)
    assert report.approximate_alignment == []
    assert report.is_complete
    assert "comparison_incomplete" not in report.as_dict()
    code, out, _ = _cli(cap_a, cap_b, "text")
    assert code == 0
    assert "No differences found." in out
