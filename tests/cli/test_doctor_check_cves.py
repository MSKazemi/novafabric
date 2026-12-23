"""``nova doctor --check-cves`` reads an advisory snapshot offline (ADR-0249 D4, #234).

It never goes online: with no snapshot it fails and says how to get one, and
every report states the snapshot date, so an old answer is never read as live.
"""

from __future__ import annotations

import json
import re
import socket
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.export_blob import advisory_snapshot

runner = CliRunner()

ADV = {
    "id": "GHSA-aaaa-bbbb-cccc",
    "aliases": ["CVE-2026-0001"],
    "summary": "template sandbox escape",
    "severity": "HIGH",
    "fixed_in": ["3.1.5"],
}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / ".nf"))
    monkeypatch.delenv("NOVAFABRIC_ADVISORY_SNAPSHOT", raising=False)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("nova doctor --check-cves opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _installed(monkeypatch: pytest.MonkeyPatch, pairs: list[tuple[str, str]]) -> None:
    monkeypatch.setattr(advisory_snapshot, "installed_distributions", lambda: pairs)


def _snapshot(tmp_path: Path, packages: list[dict[str, Any]], **over: Any) -> Path:
    doc = {
        "schema": advisory_snapshot.SCHEMA,
        "source": "https://api.osv.dev",
        "ecosystem": "PyPI",
        "snapshot_at": "2026-12-01T10:00:00Z",
        "packages": packages,
        **over,
    }
    path = tmp_path / "osv-snapshot.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _flat(text: str) -> str:
    return " ".join(text.split())


def _doctor(*args: str) -> Any:
    return runner.invoke(app, ["doctor", "--check-cves", *args])


def test_an_affected_installed_package_fails_and_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, [("jinja2", "3.1.4"), ("requests", "2.32.5")])
    path = _snapshot(
        tmp_path,
        [
            {"name": "Jinja2", "version": "3.1.4", "advisories": [ADV]},
            {"name": "requests", "version": "2.32.5", "advisories": []},
        ],
    )
    result = _doctor("--advisory-snapshot", str(path))
    assert result.exit_code == 1, result.output
    out = _flat(result.output)
    assert re.search(r"as of 2026-12-01 \(\d+ days? old\)", out), out
    assert "published after that date are not shown" in out
    assert "jinja2 3.1.4" in out
    assert "GHSA-aaaa-bbbb-cccc" in out
    assert "HIGH" in out
    assert "fixed in 3.1.5" in out
    assert "1 installed package has advisories" in out


def test_no_affected_package_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _installed(monkeypatch, [("requests", "2.32.5")])
    path = _snapshot(tmp_path, [{"name": "requests", "version": "2.32.5", "advisories": []}])
    result = _doctor("--advisory-snapshot", str(path))
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert "as of 2026-12-01" in out
    assert "No advisory in the snapshot affects the 1 covered package installed here" in out


def test_uncovered_packages_warn_but_do_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, [("requests", "2.32.6"), ("left-pad", "1.0"), ("idna", "3.10")])
    path = _snapshot(
        tmp_path,
        [
            {"name": "requests", "version": "2.32.5", "advisories": [ADV]},
            {"name": "idna", "version": "3.10", "advisories": []},
        ],
    )
    result = _doctor("--advisory-snapshot", str(path))
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert "WARN" in out
    assert "2 installed packages are not covered by the snapshot" in out
    assert "requests 2.32.6 (snapshot has 2.32.5)" in out
    assert "left-pad 1.0" in out


def test_a_long_uncovered_list_is_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _installed(monkeypatch, [(f"pkg{i:02d}", "1.0") for i in range(25)])
    result = _doctor("--advisory-snapshot", str(_snapshot(tmp_path, [])))
    out = _flat(result.output)
    assert "25 installed packages are not covered" in out
    assert "pkg09 1.0" in out
    assert "pkg10 1.0" not in out
    assert "and 15 more" in out


def test_the_environment_variable_names_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, [("idna", "3.10")])
    snapshot = _snapshot(tmp_path, [{"name": "idna", "version": "3.10", "advisories": []}])
    monkeypatch.setenv("NOVAFABRIC_ADVISORY_SNAPSHOT", str(snapshot))
    result = _doctor()
    assert result.exit_code == 0, result.output
    assert "as of 2026-12-01" in _flat(result.output)


def test_no_snapshot_fails_and_never_goes_online() -> None:
    result = _doctor()
    assert result.exit_code == 1
    out = _flat(result.output)
    assert "--advisory-snapshot" in out
    assert "nothing is fetched" in out


@pytest.mark.parametrize(
    ("setup", "needle"),
    [
        (lambda p: p / "absent.json", "no advisory snapshot"),
        (lambda p: _snapshot(p, [], schema="other/1"), "not a valid advisory snapshot"),
    ],
)
def test_a_bad_snapshot_fails_with_its_reason(tmp_path: Path, setup: Any, needle: str) -> None:
    result = _doctor("--advisory-snapshot", str(setup(tmp_path)))
    assert result.exit_code == 1
    assert needle in _flat(result.output)


def test_snapshot_text_cannot_inject_markup_or_control_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, [("jinja2", "3.1.4")])
    hostile = {
        **ADV,
        "summary": "[bold red]x[/bold red]\x1b[2Jcleared\u202egnp.exe\u2028",
        "id": "GHSA-\x07bell\x9b2J",
    }
    path = _snapshot(tmp_path, [{"name": "jinja2", "version": "3.1.4", "advisories": [hostile]}])
    result = _doctor("--advisory-snapshot", str(path))
    assert result.exit_code == 1
    for char in ("\x1b", "\x07", "\x9b", "\u202e", "\u2028"):  # C0, C1, bidi, separator
        assert char not in result.output, repr(char)
    assert "[bold red]x[/bold red]" in result.output


def test_the_snapshot_option_without_check_cves_is_refused(tmp_path: Path) -> None:
    result = runner.invoke(app, ["doctor", "--advisory-snapshot", str(_snapshot(tmp_path, []))])
    assert result.exit_code == 2
    assert "--check-cves" in _flat(result.output)


def test_the_real_environment_is_read_by_default() -> None:
    from importlib.metadata import version

    pairs = advisory_snapshot.installed_distributions()
    assert ("pydantic", version("pydantic")) in pairs
    assert ("pydantic-core", version("pydantic_core")) in pairs  # name is normalized
    assert pairs == sorted(set(pairs))


def test_a_snapshot_covering_nothing_installed_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, [("left-pad", "1.0")])
    path = _snapshot(tmp_path, [{"name": "other", "version": "1", "advisories": []}])
    result = _doctor("--advisory-snapshot", str(path))
    assert result.exit_code == 1, result.output
    out = _flat(result.output)
    assert "covers none of the packages installed here, so nothing was checked" in out
    assert "PASS" not in out


def test_a_future_dated_snapshot_is_flagged_not_called_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch, [("idna", "3.10")])
    path = _snapshot(
        tmp_path,
        [{"name": "idna", "version": "3.10", "advisories": []}],
        snapshot_at="2999-01-01T00:00:00Z",
    )
    out = _flat(_doctor("--advisory-snapshot", str(path)).output)
    assert "as of 2999-01-01 (dated in the future" in out
    assert "0 days old" not in out


def test_no_snapshot_says_the_builder_needs_a_source_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The builder script is not in the wheel; a pip user must be told so."""
    monkeypatch.delenv("NOVAFABRIC_ADVISORY_SNAPSHOT", raising=False)
    result = _doctor()
    assert result.exit_code == 1, result.output
    out = _flat(result.output)
    assert "Nothing was checked" in out
    assert "not in the installed package: run it from a source checkout" in out
    assert "PASS" not in out
