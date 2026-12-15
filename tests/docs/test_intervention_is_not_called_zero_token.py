"""An intervention replay is not zero-token, and the product must not say it is.

It answers model calls on the supported SDK surfaces from the recorded run, but it
installs no tool dispatcher (ADR-0300): a tool, or a call on any other surface,
runs live and can spend tokens. Claims about offline scorers, which run nothing,
are a different matter and are not covered here.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from novafabric.diagnose.verify import _FIDELITY_NOTE

_ROOT = Path(__file__).resolve().parents[2]

_SOURCES = [
    "src/novafabric/cli/diagnose.py",
    "src/novafabric/diagnose/__init__.py",
    "src/novafabric/diagnose/verify.py",
]


def _zero_token(text: str) -> list[str]:
    return re.findall(r"zero[\s-]+tokens?", text, flags=re.IGNORECASE)


@pytest.mark.parametrize("path", _SOURCES)
def test_the_diagnose_sources_do_not_claim_zero_token(path: str) -> None:
    assert _zero_token((_ROOT / path).read_text(encoding="utf-8")) == []


def test_the_dashboard_hints_for_diagnose_do_not_claim_zero_token() -> None:
    generated = (
        _ROOT / "ui/dashboard/src/components/dashboard/commands/generatedCommands.ts"
    ).read_text(encoding="utf-8")
    hints = [line for line in generated.splitlines() if "intervention replay" in line]

    assert hints, "the diagnose hints moved; point this test at them"
    assert _zero_token("\n".join(hints)) == []


def test_the_printed_note_says_what_runs_live() -> None:
    assert "tools and calls on any other surface run live" in _FIDELITY_NOTE
    assert "can spend tokens" in _FIDELITY_NOTE
