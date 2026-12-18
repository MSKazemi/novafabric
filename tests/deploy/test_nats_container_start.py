"""The NATS containers publish on a port Docker picks, and survive losing the race for it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import _docker_image
import pytest

from .test_hpc_hub_auth import Docker


def _docker_that(runs: list[tuple[int, str]], calls: list[str]):  # type: ignore[no-untyped-def]
    def fake(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        calls.append(argv[1])
        code, err = runs.pop(0) if argv[1] == "run" else (0, "")
        return subprocess.CompletedProcess(argv, code, "", err)

    return fake


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    _docker_image._image_unavailable_reason.cache_clear()
    monkeypatch.setattr(_docker_image, "_RETRY_PAUSE_S", 0)


def _start() -> str:
    return Docker(network="net").start(
        Path("/conf"), "nats.conf", {}, ports=(4222,), image="nats:test"
    )


def test_a_first_port_race_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    race = "failed to listen on TCP socket: address already in use"
    monkeypatch.setattr(subprocess, "run", _docker_that([(125, race), (0, "")], calls))
    with pytest.warns(UserWarning, match="port race"):
        assert _start()
    assert calls == ["run", "rm", "run"]


def test_another_docker_error_is_raised_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    runs = [(125, "invalid mount config")]
    monkeypatch.setattr(subprocess, "run", _docker_that(runs, calls))
    with pytest.raises(_docker_image.DockerCommandError, match="invalid mount config"):
        _start()
    assert calls == ["run"]
