"""``_fast_yaml.dump`` writes the bytes ``yaml.dump(value, allow_unicode=True)`` writes."""

from __future__ import annotations

import random
from typing import Any

import pytest
import yaml

from novafabric import _fast_yaml

MANIFEST: dict[str, Any] = {
    "schema_version": "0.1.0",
    "run_id": "01MAKEKKQADN952318X4DDDR4T",
    "created_at": "2026-07-24T10:00:00Z",
    "duration_ms": 0,
    "command": ["python", "-c", "print('a: b # c')", "--x=" + "word " * 40],
    "metadata": {"otlp.spans_seen": "5", "note": "", "k: v": "- a"},
    "evidence_digests": {"trace.jsonl": {"sha256": "sha256:" + "ab" * 32, "size_bytes": 301}},
    "inputs": [],
    "nested": [[1, [2.5, None]], {"t": True, "f": float("inf")}],
}
WORDS = [
    "1", "true", "null", "~", "1.0", "2024-01-01", "=", "<<", "0x1f", "1:30", "no", "0o7", "---",
    "...", "- a", "? a", ":", "#", " a", "a ", "%YAML", "!x", "&a", "*a", "''", '"', "a  b", "\\",
]


def _python(value: Any) -> str:
    return str(yaml.dump(value, allow_unicode=True, Dumper=yaml.Dumper))


def test_a_manifest_is_written_by_libyaml_with_the_same_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not yaml.__with_libyaml__:
        pytest.skip("this PyYAML has no libyaml binding")
    expected = _python(MANIFEST)
    dumpers = []
    real = yaml.dump
    monkeypatch.setattr(
        yaml, "dump", lambda *a, **k: (dumpers.append(k.get("Dumper")), real(*a, **k))[1]
    )
    assert _fast_yaml.dump(MANIFEST) == expected
    assert dumpers == [yaml.CDumper]


@pytest.mark.parametrize("seed", range(4))
def test_random_values_are_written_with_the_same_bytes(seed: int) -> None:
    rand = random.Random(seed)
    letters = [chr(c) for c in range(32, 127)] + [" "] * 20 + list(":#-'\"") * 4

    def text(longest: int) -> str:
        if rand.random() < 0.3:
            return rand.choice(WORDS)
        return "".join(rand.choice(letters) for _ in range(rand.randint(0, longest)))

    def value(depth: int = 0) -> Any:
        pick = rand.random()
        if depth < 5 and pick < 0.3:
            return {text(rand.choice([8, 70, 200])): value(depth + 1) for _ in range(4)}
        if depth < 5 and pick < 0.5:
            return [value(depth + 1) for _ in range(rand.randint(0, 4))]
        if pick < 0.6:
            return rand.choice([None, True, 0, -5, 10**20, 1.5, 1e20, float("nan")])
        return text(rand.choice([20, 90, 400]))

    for _ in range(150):
        case = {"k": value()}
        assert _fast_yaml.dump(case) == _python(case)


SHARED = ["x"]


@pytest.mark.parametrize(
    "value",
    [
        {"emoji": "\U0001f600"}, {"accent": "é"}, {"lines": "a\nb"}, {"tab": "a\tb"},
        {"": "an empty key"}, {"k" * 130: 1}, {("a", "b"): 1}, {1: "a number key"},
        {"tuple": (1, 2)}, {"a": SHARED, "b": SHARED}, "a scalar", ["a list"], {}, None,
    ],
)
def test_what_the_two_write_differently_is_left_to_pyyaml(value: Any) -> None:
    assert _fast_yaml.dump(value) == _python(value)


def test_without_the_binding_the_text_is_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(yaml, "__with_libyaml__", False)
    monkeypatch.setattr(yaml, "CDumper", None, raising=False)
    assert _fast_yaml.dump(MANIFEST) == _python(MANIFEST)
