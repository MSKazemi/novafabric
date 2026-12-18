"""The release-image test helper reports why a ``docker`` call failed."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import _docker_image
import pytest

from . import _oci_registry as oci


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    exe = tmp_path / "docker"
    exe.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = ok ] || [ "$1" = image ]; then echo fine; exit 0; fi\n'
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
    err = _docker_image.DockerCommandError(1, "docker buildx build", "", "x" * 10_000 + "THE END")
    msg = str(err)
    assert msg.endswith("THE END")
    assert len(msg) < 10_000


def _scripted_docker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runs: list[str],
    *,
    fail_bootstrap: bool = False,
) -> Path:
    """A ``docker`` whose successive ``run`` calls follow ``runs``.

    Outcomes: "ok", "race" (host process holds the port), "allocated" (a container
    holds it) and "other". ``fail_bootstrap`` fails ``buildx inspect --bootstrap``.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    script = "\n".join(f'  {i}) outcome={o} ;;' for i, o in enumerate(runs, 1))
    exe = bin_dir / "docker"
    exe.write_text(
        "#!/bin/sh\n"
        '[ "$1" = image ] && exit 0\n'  # the image is local: not one of the calls under test
        f'echo "$*" >> "{log}"\n'
        'case "$1" in\n'
        "  run)\n"
        f'    n=$(grep -c "^run " "{log}")\n'
        '    case "$n" in\n'
        f"{script}\n"
        "      *) outcome=other ;;\n"
        "    esac\n"
        '    case "$outcome" in\n'
        '      ok) echo "cid$n"; exit 0 ;;\n'
        "      race) echo 'docker: Error response from daemon: failed to set up container "
        "networking: failed to listen on TCP socket: address already in use' >&2; exit 125 ;;\n"
        "      allocated) echo 'docker: Error response from daemon: Bind for 127.0.0.1:5 "
        "failed: port is already allocated' >&2; exit 125 ;;\n"
        "      *) echo 'docker: Error response from daemon: pull access denied' >&2; exit 125 ;;\n"
        "    esac ;;\n"
        '  port) echo "127.0.0.1:4100$(echo "$2" | tr -dc 0-9)" ;;\n'
        + ('  buildx) [ "$2" = inspect ] && exit 1; exit 0 ;;\n' if fail_bootstrap else "")
        + "  *) exit 0 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(oci.time, "sleep", lambda _s: None)
    return log


def _calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines()


def test_a_port_race_is_retried_with_a_new_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _scripted_docker(tmp_path, monkeypatch, ["race", "race", "ok"])
    assert oci._run_registry() == "cid3"
    assert [c.split()[0] for c in _calls(log)] == ["run", "run", "run"]


def test_a_port_race_on_every_attempt_fails_with_its_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _scripted_docker(tmp_path, monkeypatch, ["race", "race", "race", "ok"])
    with pytest.raises(_docker_image.DockerCommandError) as info:
        oci._run_registry()
    assert "address already in use" in str(info.value)
    assert len(_calls(log)) == _docker_image._START_ATTEMPTS


def test_any_other_failure_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _scripted_docker(tmp_path, monkeypatch, ["other", "ok"])
    with pytest.raises(_docker_image.DockerCommandError) as info:
        oci._run_registry()
    assert "pull access denied" in str(info.value)
    assert len(_calls(log)) == 1


def test_a_registry_already_started_is_removed_when_the_second_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _scripted_docker(tmp_path, monkeypatch, ["ok", "other"])
    with pytest.raises(_docker_image.DockerCommandError):
        oci.start_registries()
    calls = _calls(log)
    assert calls[-1] == "rm -f cid1"
    assert not any(c.startswith("buildx") for c in calls)


def test_a_port_held_by_another_container_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _scripted_docker(tmp_path, monkeypatch, ["allocated", "ok"])
    assert oci._run_registry() == "cid2"
    assert len(_calls(log)) == 2


def test_a_builder_that_does_not_bootstrap_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _scripted_docker(tmp_path, monkeypatch, ["ok", "ok"], fail_bootstrap=True)
    monkeypatch.setattr(oci, "_wait_ready", lambda _host: None)
    with pytest.raises(_docker_image.DockerCommandError):
        oci.start_registries()
    calls = _calls(log)
    assert calls[-3:-1] == ["rm -f cid1", "rm -f cid2"]
    assert calls[-1].startswith("buildx rm --force release-image-test-")


def test_the_nats_helper_names_stderr_too(fake_docker: Path) -> None:
    """The hub tests start their servers through this one; a bare exit 125 said nothing."""
    from .test_hpc_hub_auth import _docker

    with pytest.raises(subprocess.CalledProcessError) as info:
        _docker("run", "-d", "nats:test", image="nats:test")
    assert "registry 127.0.0.1:5000 refused" in str(info.value)
