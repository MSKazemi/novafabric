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
