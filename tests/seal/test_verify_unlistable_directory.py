"""A directory the verifier cannot list is a check that did not run, not a pass.

``Path.rglob`` skips such a directory silently, so a file added inside it was
neither listed as uncovered nor failed by ``nova verify --strict``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.trust.novaseal.capsule_verify import capsule_binding


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seal_home(tmp_path / "home", monkeypatch)


@pytest.fixture
def added(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """``(capsule, directory)``: a file added, after sealing, in a new directory."""
    capsule = sealed_capsule(tmp_path / "cap")
    directory = capsule / "extra"
    directory.mkdir()
    (directory / "injected.txt").write_text("x")
    yield capsule, directory
    directory.chmod(0o755)


def _verify(capsule: Path) -> tuple[int, dict[str, object]]:
    done = CliRunner().invoke(app, ["verify", "--json", str(capsule)])
    return done.exit_code, json.loads(done.output)


def test_a_listable_directory_reports_the_added_file(added: tuple[Path, Path]) -> None:
    capsule, _ = added

    code, report = _verify(capsule)

    assert code == 0 and report["valid"] is True
    assert report["not_covered_by_seal"] == ["extra/injected.txt"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists any directory")
@pytest.mark.parametrize("mode", [0o111, 0o000])
def test_an_unlistable_directory_fails(added: tuple[Path, Path], mode: int) -> None:
    capsule, directory = added
    directory.chmod(mode)

    code, report = _verify(capsule)

    assert code == 1 and report["valid"] is False
    assert any("cannot list the directory 'extra'" in e for e in report["binding_errors"])


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists any directory")
def test_binding_fails_when_entries_cannot_be_read(added: tuple[Path, Path]) -> None:
    # Listable but not searchable: the names are read, what they are is not.
    capsule, directory = added
    dsse = (capsule / ".seal" / "manifest.dsse").read_bytes()
    directory.chmod(0o444)

    binding = capsule_binding(capsule, dsse)
    code, report = _verify(capsule)

    assert binding.ok is False
    assert any("cannot list the directory 'extra'" in e for e in binding.errors)
    assert code == 1 and report["valid"] is False
    assert report["binding_errors"] == list(binding.errors)
    # The search for links could not look there either, and says so.
    assert any("not looked for" in e for e in report["errors"]), report["errors"]
