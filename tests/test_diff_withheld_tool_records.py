"""``nova diff`` and tool records whose content a run's content policy withheld.

Such a record holds no arguments and no result, so only keyed commitments can say
whether two of them differ: equal under one key is unchanged, unequal is changed,
and anything else is not comparable, never unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from capture import _tool_surfaces as surfaces
from typer.testing import CliRunner

from novafabric.capture._content_policy import RunContentPolicy, resolve_run_content_policy
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.capture.hooks import uninstall_all
from novafabric.cli.main import app
from novafabric.diff import DiffEngine
from novafabric.diff._engine import NOT_COMPARABLE_ONE_SIDE, NOT_COMPARABLE_UNAVAILABLE


@pytest.fixture(autouse=True)
def _clean_hooks() -> Iterator[None]:
    uninstall_all()
    yield
    uninstall_all()


def _policy(directory: Path, *, key: bool = True) -> RunContentPolicy:
    if key:
        load_or_create_digest_key(directory)
    return resolve_run_content_policy(preview=True, level="standard", key_dir=directory)


def _run(tmp: Path, policy: RunContentPolicy | None, surface: str = "record-tool") -> Path:
    capsule = surfaces.SURFACES[surface](tmp, surfaces.writers(policy))
    (capsule / "capsule.yaml").write_text(f"run_id: {surfaces.RUN_ID}\n")  # what the CLI needs
    return capsule


def _pairs(a: Path, b: Path) -> list[dict[str, Any]]:
    return DiffEngine().compare(a, b).tool_call_pairs


def _exit_code(a: Path, b: Path) -> int:
    result = CliRunner().invoke(app, ["diff", str(a), str(b), "--assert-no-regressions"])
    assert "No capsule" not in result.output, result.output
    return result.exit_code


@pytest.mark.parametrize("env_level", ["standard", "forensic"])
@pytest.mark.parametrize("surface", ["record-tool", "mcp-hook", "mcp-http"])
def test_the_same_content_under_one_key_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, surface: str, env_level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", env_level)
    policy = _policy(tmp_path / "keyhome")
    a, b = _run(tmp_path / "a", policy, surface), _run(tmp_path / "b", policy, surface)

    pairs = _pairs(a, b)

    assert len(pairs) == 2
    for pair in pairs:
        assert pair["changed"] is False, pair
        assert pair["content_changed"] is False
    assert _exit_code(a, b) == 0


@pytest.mark.parametrize("env_level", ["standard", "forensic"])
@pytest.mark.parametrize(
    ("name", "flag"),
    [("ARG", "arguments_changed"), ("RESULT", "result_changed"), ("ERROR", None)],
)
def test_different_content_under_one_key_is_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, flag: str | None, env_level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", env_level)
    policy = _policy(tmp_path / "keyhome")
    a = _run(tmp_path / "a", policy)
    monkeypatch.setattr(surfaces, name, "something else entirely")
    b = _run(tmp_path / "b", policy)

    pairs = _pairs(a, b)

    if name == "ERROR" and env_level == "standard":
        # Below forensic the error text never reaches the record, as in a legacy run.
        assert [p["changed"] for p in pairs] == [False, False]
        return
    changed = [p for p in pairs if p["changed"]]
    assert changed, pairs
    assert all(p["content_changed"] for p in changed)
    if flag is not None:
        assert any(p[flag] for p in changed), pairs
    assert _exit_code(a, b) == 1


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        ("another-key", "digest from another installation"),
        ("no-key", NOT_COMPARABLE_UNAVAILABLE),
        ("legacy", NOT_COMPARABLE_ONE_SIDE),
    ],
)
@pytest.mark.parametrize("env_level", ["standard", "forensic"])
def test_anything_else_is_not_comparable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: str, reason: str, env_level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", env_level)
    a = _run(tmp_path / "a", _policy(tmp_path / "keyhome"))
    policy = {
        "another-key": lambda: _policy(tmp_path / "other-keyhome"),
        "no-key": lambda: _policy(tmp_path / "empty-keyhome", key=False),
        "legacy": lambda: None,
    }[other]()
    b = _run(tmp_path / "b", policy)

    for left, right in ((a, b), (b, a)):
        pairs = _pairs(left, right)
        assert len(pairs) == 2
        for pair in pairs:
            assert pair["content_not_comparable"] == reason
            assert pair["result_changed"] is False and pair["arguments_changed"] is False
        assert _exit_code(left, right) == 2


def test_reordered_calls_still_pair_by_their_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    policy = _policy(tmp_path / "keyhome")
    a = _run(tmp_path / "a", policy)
    path = a / "tool-calls.jsonl"
    first = json.loads(path.read_text().splitlines()[0])
    second = json.loads(path.read_text().splitlines()[0])
    # Two calls of one tool with different arguments, then the same two swapped.
    second["extensions"]["io.novafabric.content"]["arguments_digest"] = "C" * 64
    second["tool_call_id"] = "01HXTEST000000000000000002"
    path.write_text("".join(json.dumps(r) + "\n" for r in (first, second)))
    b = tmp_path / "b"
    b.mkdir()
    (b / "tool-calls.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (second, first)))

    pairs = _pairs(a, b)

    assert [p["changed"] for p in pairs] == [False, False], pairs
