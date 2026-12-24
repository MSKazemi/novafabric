"""A seal config that cannot be looked at is reported, never taken for "not configured"."""

from __future__ import annotations

import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from novafabric.capture import finalize
from novafabric.trust.novaseal.config import SealConfigError, load_signing_profile


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "nf"
    root.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delitem(sys.modules, "novafabric.trust.novaseal.config", raising=False)
    return root


def _lstat_fails(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    real = os.lstat

    def lstat(path: object, **kwargs: object) -> os.stat_result:
        if str(path).endswith("novaseal.yaml"):
            raise OSError(code, os.strerror(code), str(path))
        return real(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(finalize.os, "lstat", lstat)


@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO, errno.ESTALE, errno.ELOOP])
def test_a_config_that_cannot_be_looked_at_may_be_there(
    home: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    _lstat_fails(monkeypatch, code)
    assert finalize._sealing_may_be_configured() is True


@pytest.mark.parametrize("code", [errno.ENOENT, errno.ENOTDIR])
def test_a_config_that_is_certainly_absent_is_not_asked_for(
    home: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    _lstat_fails(monkeypatch, code)
    assert finalize._sealing_may_be_configured() is False


def test_no_home_directory_at_all_never_breaks_the_capture(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _none() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(finalize, "nova_home", _none)
    assert finalize._sealing_may_be_configured() is True


def test_the_profile_loader_does_not_call_an_unreadable_config_absent(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_signing_profile() is None

    _lstat_fails(monkeypatch, errno.EACCES)
    with pytest.raises(SealConfigError, match="PermissionError"):
        load_signing_profile()


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="root can read every directory"
)
def test_a_capture_with_an_unreadable_home_says_that_it_is_not_sealed(
    home: Path, tmp_path: Path
) -> None:
    (home / "novaseal.yaml").write_text("profile: local\n")
    store = tmp_path / "runs"
    home.chmod(0)
    try:
        # A process of its own: here NovaSeal is loaded already, which skips the shortcut.
        done = subprocess.run(
            [sys.executable, "-c", "from novafabric.cli.main import app; app()", "capture",
             "--output-dir", str(store), "--", sys.executable, "-c", "print(1)"],
            capture_output=True, text=True, timeout=120, check=False,
        )
    finally:
        home.chmod(0o700)
    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    assert "Capsule not sealed" in output
    [manifest] = store.glob("*/capsule.yaml")
    error = yaml.safe_load(manifest.read_text())["metadata"]["finalization_error"]
    assert "PermissionError" in error
