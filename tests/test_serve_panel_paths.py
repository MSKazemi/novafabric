"""The ``nova serve`` startup panel must print resolved paths, not a guessed literal.

The panel used to hardcode ``~/.novafabric/.serve-token`` and
``~/.novafabric/registry.db``. Both are wrong whenever ``NOVAFABRIC_HOME`` or
``NOVAFABRIC_DB_PATH`` is set — which is the normal configuration on the
development machine, where the real files live under
``$NOVAFABRIC_HOME``. The token line matters most: it is the *recovery*
instruction. Someone whose dashboard link does not work is told to read a token
out of a file that does not exist at the path they were given, so the one
documented way to recover from a bad link sends them to an empty directory.

These tests assert the panel names the paths the process actually used.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture()
def nova_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point every NovaFabric path at a tmp dir, as a real operator's env does."""
    home = tmp_path / "nova-home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_TOKEN", raising=False)
    return home


def _panel(nova_home: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run ``nova serve`` up to the point uvicorn would block, return the panel."""
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    result = runner.invoke(
        app, ["serve", "--experimental", "--no-browser", "--port", "4399"]
    )
    assert result.exit_code == 0, result.output
    # Rich wraps the panel at the terminal width, so a long path or token is
    # split across lines. Strip ALL whitespace: the panel contains no path or
    # token with a space in it, so this reassembles them without gluing two
    # separate words into a false match inside a path.
    return re.sub(r"\s+", "", result.output.replace("│", ""))


def test_panel_names_the_token_file_that_was_actually_written(
    nova_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _panel(nova_home, monkeypatch)
    written = nova_home / ".serve-token"
    assert written.exists(), "serve must write the token file it advertises"
    # The panel must point at the real file, not at the ~/.novafabric guess.
    assert str(written) in text, f"panel does not name {written}:\n{text}"
    assert "~/.novafabric/.serve-token" not in text


def test_panel_names_the_resolved_registry_path(
    nova_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _panel(nova_home, monkeypatch)
    assert str(nova_home / "registry.db") in text
    assert "~/.novafabric/registry.db" not in text


def test_the_panel_names_the_file_that_holds_the_token(
    nova_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recovery path must actually work: the named file holds the server's token."""
    from novafabric.serve.auth import generate_token

    monkeypatch.setattr("novafabric.cli.serve._stdout_is_terminal", lambda: True)
    text = _panel(nova_home, monkeypatch)
    on_disk = (nova_home / ".serve-token").read_text().strip()
    assert on_disk and generate_token() == on_disk
    assert str(nova_home / ".serve-token") in text
    assert "?ticket=" in text and on_disk not in text, "a link carries a ticket, not the token"


def test_app_is_built_with_the_resolved_registry_path(
    nova_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_app must get the registry path, never None.

    With None the runs-index routes (``/api/analytics/summary``) answered
    "the runs index does not exist yet" for every default ``nova serve``,
    even with capsules on disk and the registry present.
    """
    import novafabric.serve.app as serve_app

    seen: dict[str, object] = {}
    real = serve_app.create_app

    def spy(*args: object, **kwargs: object):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(serve_app, "create_app", spy)
    _panel(nova_home, monkeypatch)
    assert seen["db_path"] == nova_home / "registry.db"


def test_a_non_terminal_start_prints_the_fingerprint_not_the_token(
    nova_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under systemd, Docker or CI stdout is a collected log: never the admin token."""
    from novafabric.serve.auth import token_fingerprint

    monkeypatch.setattr("novafabric.cli.serve._stdout_is_terminal", lambda: False)
    text = _panel(nova_home, monkeypatch)
    on_disk = (nova_home / ".serve-token").read_text().strip()
    assert on_disk and on_disk not in text, "the admin token reached a non-terminal stdout"
    assert "token=" not in text and "ticket=" not in text
    assert "novaserve--new-link" in text  # _panel drops the wrapping and spaces
    assert token_fingerprint(on_disk) in text
    assert str(nova_home / ".serve-token") in text


def test_force_color_does_not_count_as_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI sets FORCE_COLOR while logging stdout; rich would then call it a terminal."""
    import io

    from novafabric.cli.serve import _stdout_is_terminal

    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setattr("sys.stdout", io.StringIO())
    assert _stdout_is_terminal() is False
