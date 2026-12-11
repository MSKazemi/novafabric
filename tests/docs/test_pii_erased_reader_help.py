"""`nova pii erase --help`, the feature tour and the envelope reader tell the truth.

Only the Python reader in ``novafabric.pii.envelope`` renders an erased envelope
as ``[erased]``; ``nova diff``, ``nova search``, the API and the dashboard print
the stored token.
The help text and the tour used to say "readers render [erased]", and
``render_value`` claimed it never raises although an unreadable ``dek.db``
raises ``sqlite3.Error`` through it.
"""

from __future__ import annotations

import re
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.pii import envelope

REPO = Path(__file__).resolve().parents[2]
TOUR = REPO / "docs" / "tutorials" / "feature-tour.md"


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_erase_help_names_the_python_reader() -> None:
    result = CliRunner().invoke(app, ["pii", "erase", "--help"])
    assert result.exit_code == 0, result.output
    assert isinstance(result.exception, SystemExit) or result.exception is None
    text = _squash(result.output)
    assert "readers render the placeholder" not in text
    assert "novafabric.pii.envelope" in text
    assert "nova diff" in text
    assert "nova search" in text
    assert "nova show" not in text  # no such command


def test_feature_tour_erased_mentions_name_the_python_reader() -> None:
    paragraphs = re.split(r"\n\s*\n", TOUR.read_text(encoding="utf-8"))
    mentions = [p for p in paragraphs if "`[erased]`" in p]
    assert mentions
    for paragraph in mentions:
        assert "novafabric.pii.envelope" in paragraph, paragraph[:200]
    assert "readers show `[erased]`" not in TOUR.read_text(encoding="utf-8")


def test_render_value_docstring_does_not_promise_never_raising() -> None:
    doc = envelope.render_value.__doc__ or ""
    assert "Never raises." not in doc
    assert "sqlite3.Error" in doc
    assert "sqlite3.Error" in (envelope.read_capsule_file.__doc__ or "")
