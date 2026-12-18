"""``novafabric.buildinfo``: which commit a build came from, and ``"unknown"`` when none is known.

A candidate and the release cut from it share a version, so ``nova --version`` and
``/api/version`` report the commit stamped into the wheel. An unstamped build never
invents one: it says ``unknown``.
"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric import buildinfo
from novafabric.cli.main import app

SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_BUILD_SHA", raising=False)
    monkeypatch.setattr(buildinfo, "_git_sha_cache", None)
    # No stamp unless a test installs one (a wheel built here would carry a real one).
    monkeypatch.setitem(sys.modules, "novafabric._build_info", None)


def _stamp(monkeypatch: pytest.MonkeyPatch, value: object) -> None:
    module = types.ModuleType("novafabric._build_info")
    module.BUILD_SHA = value  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "novafabric._build_info", module)


def _no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise AssertionError("git must not be run")

    monkeypatch.setattr(buildinfo.subprocess, "run", boom)


def _layout(monkeypatch: pytest.MonkeyPatch, root: Path, *, src_layout: bool, dot_git: bool) -> None:
    """Pretend the module lives at ``root/src/novafabric`` (checkout) or ``root/site-packages/novafabric``."""
    pkg = root / ("src" if src_layout else "site-packages") / "novafabric"
    pkg.mkdir(parents=True)
    if dot_git:
        (root / ".git").mkdir()
    monkeypatch.setattr(buildinfo, "__file__", str(pkg / "buildinfo.py"))


def test_the_stamp_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _stamp(monkeypatch, SHA)
    _no_git(monkeypatch)
    assert buildinfo.stamped_build_sha() == SHA
    assert buildinfo.detect_build_sha() == SHA


def test_the_environment_overrides_the_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    _stamp(monkeypatch, SHA)
    monkeypatch.setenv("NOVA_BUILD_SHA", "cafebabe1234567")
    assert buildinfo.detect_build_sha() == "cafebabe1234567"


@pytest.mark.parametrize("bad", ["unknown", "", "XYZ", "abc", SHA.upper(), SHA + "0", None, 7])
def test_a_malformed_stamp_is_not_a_commit(monkeypatch: pytest.MonkeyPatch, bad: object) -> None:
    _stamp(monkeypatch, bad)
    assert buildinfo.stamped_build_sha() is None


def test_an_unstamped_installed_build_says_unknown_and_never_runs_git(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A virtualenv inside someone else's repository: a .git above it is not this package's.
    _layout(monkeypatch, tmp_path, src_layout=False, dot_git=True)
    _no_git(monkeypatch)
    assert buildinfo.detect_build_sha() == "unknown"


def test_a_source_checkout_without_a_stamp_uses_git_when_it_can(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _layout(monkeypatch, tmp_path, src_layout=True, dot_git=True)
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=SHA + "\n", stderr="")

    monkeypatch.setattr(buildinfo.subprocess, "run", fake_run)
    assert buildinfo.detect_build_sha() == SHA
    assert seen and seen[0][:4] == ["git", "-C", str(tmp_path / "src" / "novafabric"), "rev-parse"]


@pytest.mark.parametrize("failure", ["missing", "timeout", "garbage", "nonzero"])
def test_a_source_checkout_without_usable_git_says_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    _layout(monkeypatch, tmp_path, src_layout=True, dot_git=True)

    def fake_run(argv: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        if failure == "missing":
            raise FileNotFoundError("git")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, 2)
        if failure == "garbage":
            return subprocess.CompletedProcess(argv, 0, stdout="not a sha\n", stderr="")
        return subprocess.CompletedProcess(argv, 128, stdout=SHA, stderr="fatal")

    monkeypatch.setattr(buildinfo.subprocess, "run", fake_run)
    assert buildinfo.detect_build_sha() == "unknown"


def test_a_source_tree_without_dot_git_says_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A tarball of the source: the layout is right, there is no history.
    _layout(monkeypatch, tmp_path, src_layout=True, dot_git=False)
    _no_git(monkeypatch)
    assert buildinfo.detect_build_sha() == "unknown"


def test_the_observability_helper_reports_the_same_build(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.server.observability import build_version_payload, detect_git_sha

    _stamp(monkeypatch, SHA)
    assert detect_git_sha() == SHA
    assert build_version_payload(schema_revision="x")["git_sha"] == SHA


def test_nova_version_prints_the_version_and_the_build(monkeypatch: pytest.MonkeyPatch) -> None:
    _stamp(monkeypatch, SHA)
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0, result.output
    lines = result.output.strip().splitlines()
    assert len(lines) == 1, "stdout stays one line for scripts"
    assert lines[0].endswith(f"(build {SHA})"), lines[0]


def test_nova_version_of_an_unstamped_build_says_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _layout(monkeypatch, tmp_path, src_layout=False, dot_git=False)
    result = CliRunner().invoke(app, ["-V"])
    assert result.exit_code == 0, result.output
    assert result.output.strip().endswith("(build unknown)"), result.output
