"""The release-image test helper reports why a ``docker`` call failed."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from . import _oci_registry as oci


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    exe = tmp_path / "docker"
    exe.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = ok ]; then echo fine; exit 0; fi\n'
        "echo 'ERROR: failed to solve: registry 127.0.0.1:5000 refused' >&2\n"
        "exit 3\n"
    )
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return exe


def test_a_failed_call_names_its_stderr(fake_docker: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError) as info:
        oci.docker("buildx", "build")
    assert info.value.returncode == 3
    assert "registry 127.0.0.1:5000 refused" in str(info.value)
    assert "exit status 3" in str(info.value)


def test_check_false_returns_the_result_without_raising(fake_docker: Path) -> None:
    res = oci.docker("buildx", "build", check=False)
    assert res.returncode == 3
    assert "refused" in res.stderr


def test_a_successful_call_returns_its_output(fake_docker: Path) -> None:
    assert oci.docker("ok").stdout == "fine\n"


def test_a_long_stderr_is_cut_to_its_end() -> None:
    err = oci.DockerCommandError(1, "docker buildx build", "", "x" * 10_000 + "THE END")
    msg = str(err)
    assert msg.endswith("THE END")
    assert len(msg) < 10_000
