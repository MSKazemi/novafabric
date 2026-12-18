"""``skip_if_image_rate_limited`` skips on a registry rate limit and on nothing else."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

import _docker_image as helper
import pytest


def _run(returncodes_and_text):
    seq = iter(returncodes_and_text)

    def fake(argv, **kw):
        rc, err = next(seq)
        return subprocess.CompletedProcess(argv, rc, stdout=b"", stderr=err)

    return fake


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    helper._image_unavailable_reason.cache_clear()
    monkeypatch.setattr(helper, "_PULL_PAUSE_S", 0, raising=False)


def test_rate_limited_pull_is_reported() -> None:
    err = b"Error response from daemon: toomanyrequests: You have reached your unauthenticated pull rate limit."
    with patch.object(subprocess, "run", _run([(1, b"No such image"), (1, err)])):
        assert "rate limit" in (helper._image_unavailable_reason("x:1") or "")


def test_a_local_image_is_available() -> None:
    with patch.object(subprocess, "run", _run([(0, b"")])):
        assert helper._image_unavailable_reason("x:2") is None


def test_a_successful_pull_is_available() -> None:
    with patch.object(subprocess, "run", _run([(1, b"No such image"), (0, b"")])):
        assert helper._image_unavailable_reason("x:3") is None


def test_other_pull_failures_are_not_skipped() -> None:
    err = b"Error response from daemon: pull access denied for nope, repository does not exist"
    answers = [(1, b"No such image")] + [(1, err)] * 3
    with patch.object(subprocess, "run", _run(answers)), pytest.warns(UserWarning):
        assert helper._image_unavailable_reason("nope:1") is None


def test_skip_function_skips_only_on_a_rate_limit() -> None:
    with patch.object(helper, "_image_unavailable_reason", return_value="docker registry rate limit"):
        with pytest.raises(pytest.skip.Exception):
            helper.skip_if_image_rate_limited("x:4")
    with patch.object(helper, "_image_unavailable_reason", return_value=None):
        helper.skip_if_image_rate_limited("x:5")  # no exception


class _Docker:
    """Stands in for ``subprocess.run``: the image is absent, pulls fail ``failures`` times."""

    def __init__(self, failures: int = 0, error: bytes = b"net/http: TLS handshake timeout") -> None:
        self.failures, self.error = failures, error
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        assert kwargs["timeout"], "a docker call with no timeout is not bounded"
        self.calls.append(argv[1:])
        if argv[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(argv, 1, b"", b"No such image")
        if argv[1] == "pull" and self.failures:
            self.failures -= 1
            return subprocess.CompletedProcess(argv, 1, b"", self.error)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def verbs(self) -> list[str]:
        return [call[0] for call in self.calls]


def test_a_failed_pull_is_tried_again() -> None:
    docker = _Docker(failures=2)
    with patch.object(subprocess, "run", docker):
        assert helper._image_unavailable_reason("a:1") is None
    assert docker.verbs() == ["image", "pull", "pull", "pull"]


def test_the_last_failure_says_what_docker_said() -> None:
    docker = _Docker(failures=9)
    with patch.object(subprocess, "run", docker), pytest.warns(UserWarning, match="TLS handshake"):
        assert helper._image_unavailable_reason("a:2") is None
    assert docker.verbs().count("pull") == 3


def test_a_rate_limit_is_not_retried() -> None:
    docker = _Docker(failures=9, error=b"toomanyrequests: slow down")
    with patch.object(subprocess, "run", docker):
        assert "rate limit" in (helper._image_unavailable_reason("a:3") or "")
    assert docker.verbs().count("pull") == 1  # each try counts against the limit


def test_a_pull_that_hangs_is_an_attempt_too() -> None:
    def hang(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv[1] == "pull":
            raise subprocess.TimeoutExpired(argv, 5)
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    with patch.object(subprocess, "run", hang), pytest.warns(UserWarning, match="3 attempts"):
        assert helper._image_unavailable_reason("a:4") is None


def test_docker_run_pulls_its_image_first() -> None:
    docker = _Docker()
    with patch.object(subprocess, "run", docker):
        helper.run_docker("run", "--rm", "a:5", "true", image="a:5", timeout=5)
    assert docker.verbs() == ["image", "pull", "run"]


@pytest.mark.parametrize("image", [None, "b:1"])
def test_docker_run_without_naming_its_image_is_refused(image: str | None) -> None:
    docker = _Docker()
    with patch.object(subprocess, "run", docker), pytest.raises(ValueError, match="image="):
        helper.run_docker("run", "--rm", "a:6", image=image, timeout=5)
    assert docker.calls == []


def test_a_testcontainer_has_its_image_pulled_before_it_starts() -> None:
    order: list[str] = []

    class Box:
        image = "a:7"

        def start(self) -> None:
            order.append("start")

        def stop(self) -> None:
            order.append("stop")

    with patch.object(helper, "skip_if_image_rate_limited", lambda image: order.append(image)):
        with helper.started_container("box", Box):
            pass
    assert order.index("a:7") < order.index("start")


_RACE = "docker: Error response from daemon: failed to listen on TCP socket: address already in use"
_HELD = "docker: Error response from daemon: Bind for 127.0.0.1:5 failed: port is already allocated"


class _Starts:
    """Stands in for ``subprocess.run``: the image is local, ``run``/``start`` follow ``outcomes``."""

    def __init__(self, *outcomes: tuple[int, str]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        self.calls.append(argv[1:])
        code, err = self.outcomes.pop(0) if argv[1] in ("run", "start") else (0, "")
        return subprocess.CompletedProcess(argv, code, "cid\n" if code == 0 else "", err)

    def verbs(self) -> list[str]:
        return [call[0] for call in self.calls]


@pytest.fixture
def _no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "_RETRY_PAUSE_S", 0)


def _run_named(*extra: str) -> subprocess.CompletedProcess[str]:
    return helper.run_docker(
        "run", "-d", "--name", "box", "-p", "127.0.0.1:0:4222", "p:1", *extra,
        image="p:1", timeout=5,
    )  # fmt: skip


@pytest.mark.parametrize("race", [_RACE, _HELD])
def test_a_run_that_lost_its_port_is_run_again(_no_pause: None, race: str) -> None:
    docker = _Starts((125, race), (0, ""))
    with patch.object(subprocess, "run", docker), pytest.warns(UserWarning, match="port race"):
        assert _run_named().stdout == "cid\n"
    # the failed run leaves its container behind, holding the name
    assert docker.verbs() == ["run", "rm", "run"]
    assert docker.calls[1] == ["rm", "-f", "box"]


def test_a_port_race_on_every_run_raises_what_docker_said(_no_pause: None) -> None:
    docker = _Starts(*[(125, _RACE)] * 3)
    with patch.object(subprocess, "run", docker), pytest.warns(UserWarning):
        with pytest.raises(helper.DockerCommandError, match="address already in use"):
            _run_named()
    assert docker.verbs().count("run") == 3


@pytest.mark.parametrize(
    ("code", "err"),
    [
        (125, "docker: Error response from daemon: pull access denied"),
        # not 125: the container ran, and it is its own program that says this
        (1, "listen tcp 0.0.0.0:4222: bind: address already in use"),
    ],
)
def test_any_other_run_failure_is_raised_at_once(_no_pause: None, code: int, err: str) -> None:
    docker = _Starts((code, err))
    with patch.object(subprocess, "run", docker), pytest.raises(helper.DockerCommandError):
        _run_named()
    assert docker.verbs() == ["run"]


def test_only_the_name_docker_gave_the_container_is_removed(_no_pause: None) -> None:
    docker = _Starts((125, _RACE), (0, ""))
    with patch.object(subprocess, "run", docker), pytest.warns(UserWarning):
        # after the image, ``--name`` belongs to the program in the container
        helper.run_docker("run", "-d", "p:2", "--name", "theirs", image="p:2", timeout=5)
    assert docker.verbs() == ["run", "run"]


def test_a_start_that_lost_its_port_keeps_the_container(_no_pause: None) -> None:
    docker = _Starts((1, _RACE), (0, ""))
    with patch.object(subprocess, "run", docker), pytest.warns(UserWarning):
        helper.run_docker("start", "box", timeout=5)
    assert docker.calls == [["start", "box"], ["start", "box"]]


def test_a_command_that_publishes_nothing_is_not_retried(_no_pause: None) -> None:
    docker = _Starts()
    docker_said = subprocess.CompletedProcess([], 125, "", _RACE)
    with patch.object(subprocess, "run", lambda argv, **kw: docker_said):
        assert helper.run_docker("exec", "box", "true", check=False, timeout=5) is docker_said
    assert docker.calls == []
