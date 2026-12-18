"""A container that fails to start is a failure, not a quiet skip.

A shared Postgres container once failed to start in a release-gate run and 68 tests
skipped with the run still green: the fixture turned every exception into
``pytest.skip``. Skipping stays right for reasons outside the code: no Docker daemon,
or a registry rate limit.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import _docker_image
import pytest

TESTS = Path(__file__).parent


@contextmanager
def fails(match: str = "") -> Iterator[None]:
    """The block must *fail*. ``pytest.raises(pytest.fail.Exception)`` lets a skip pass
    straight through and marks this test skipped, so the run stays green."""
    with pytest.raises(BaseException, match=match or None) as caught:  # noqa: PT011
        yield
    assert caught.type is pytest.fail.Exception, repr(caught.value)


@pytest.fixture(autouse=True)
def _no_pulls(monkeypatch: pytest.MonkeyPatch) -> None:
    """The containers here are fakes: there is no image to pull."""
    monkeypatch.setattr(_docker_image, "_pull_before_start", lambda _container: None)


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    def _set(answers: bool) -> None:
        monkeypatch.setattr(_docker_image, "docker_daemon_answers", lambda: answers)

    return _set


def test_a_start_failure_with_a_daemon_is_a_failure(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    with fails("Postgres did not start: RuntimeError: port never opened"):
        _docker_image.container_start_failed("Postgres", RuntimeError("port never opened"))


@pytest.mark.parametrize(
    "message",
    ["driver failed: address already in use", "500 Server Error: Internal Server Error", ""],
)
def test_other_start_errors_are_failures(daemon, message: str) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    with fails("Postgres did not start: RuntimeError"):
        _docker_image.container_start_failed("Postgres", RuntimeError(message))


def test_without_a_daemon_it_skips(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(False)
    with pytest.raises(pytest.skip.Exception, match="Postgres"):
        _docker_image.container_start_failed("Postgres", RuntimeError("no socket"))


@pytest.mark.parametrize(
    "message", ["toomanyrequests: slow down", "You have reached your pull RATE LIMIT"]
)
def test_a_registry_rate_limit_still_skips(daemon, message: str) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    with pytest.raises(pytest.skip.Exception, match="rate limit"):
        _docker_image.container_start_failed("Postgres", RuntimeError(message))


def test_an_unreachable_daemon_is_reported_as_not_answering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:1")
    assert _docker_image.docker_daemon_answers() is False


class _FakeClient:
    def __init__(self, ping: object) -> None:
        self._ping = ping

    def ping(self) -> object:
        if isinstance(self._ping, Exception):
            raise self._ping
        return self._ping

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("ping", "answers"), [(True, True), (False, False), (OSError("refused"), False)]
)
def test_the_daemon_check_reports_what_the_ping_says(
    monkeypatch: pytest.MonkeyPatch, ping: object, answers: bool
) -> None:
    docker = pytest.importorskip("docker")
    monkeypatch.setattr(docker, "from_env", lambda **_: _FakeClient(ping))
    assert _docker_image.docker_daemon_answers() is answers


def test_a_rate_limit_named_early_in_a_long_error_still_skips(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    with pytest.raises(pytest.skip.Exception, match="rate limit"):
        _docker_image.container_start_failed("some image", "toomanyrequests " + "x" * 5000)


class _FakeHandle:
    def __init__(self, fail_on: str = "") -> None:
        self.fail_on, self.calls = fail_on, []  # type: ignore[var-annotated]

    def start(self) -> None:
        self.calls.append("start")
        if self.fail_on == "start":
            raise RuntimeError("boom on start")

    def stop(self) -> None:
        self.calls.append("stop")
        if self.fail_on == "stop":
            raise RuntimeError("boom on stop")


def test_a_started_container_is_stopped(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    box = _FakeHandle()
    with _docker_image.started_container("Postgres", lambda: box) as got:
        assert got is box
    assert box.calls == ["start", "stop"]


@pytest.mark.parametrize("stage", ["create", "start", "ready"])
def test_every_stage_of_starting_is_covered(daemon, stage: str) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    box = _FakeHandle("start" if stage == "start" else "")

    def create() -> _FakeHandle:
        if stage == "create":
            raise RuntimeError("boom on create")
        return box

    def ready(_: _FakeHandle) -> None:
        if stage == "ready":
            raise RuntimeError("boom on ready")

    with fails(f"boom on {stage}"):
        with _docker_image.started_container("Postgres", create, ready):
            pytest.fail("the body must not run")
    assert box.calls == ([] if stage == "create" else ["start", "stop"])


def test_a_failing_stop_warns_and_is_not_called_a_start_failure(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    with pytest.warns(UserWarning, match="did not stop"):
        with _docker_image.started_container("Postgres", lambda: _FakeHandle("stop")):
            pass


def test_an_error_in_the_body_is_not_turned_into_a_start_failure(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    box = _FakeHandle()
    with pytest.raises(ValueError, match="from the body"):
        with _docker_image.started_container("Postgres", lambda: box):
            raise ValueError("from the body")
    assert box.calls == ["start", "stop"]


#: Reasons a docker-related test may skip. A new reason is added here on purpose;
#: "it did not start" is not one of them.
_ALLOWED_REASONS = re.compile(
    r"not installed|not on PATH|daemon not reachable|CLI not available|Docker is not available"
    r"|opt-in only|console script|pg_dump major|pg client older|no values\.yaml|not a tracked image"
    r"|still lists them as in review"
)


_SKIPS = {"pytest.skip", "skip", "pytest.xfail", "xfail", "pytest.skip.Exception"}
#: Fine at module level; inside a handler it hides the error like any other skip.
_SKIPS_IN_HANDLER = _SKIPS | {"pytest.importorskip", "importorskip"}


def _skip_calls(tree: ast.AST, names: set[str] = _SKIPS) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) in names
    ]


def _offenders(source: str) -> list[int]:
    tree = ast.parse(source)
    lines = {
        call.lineno for call in _skip_calls(tree) if not _ALLOWED_REASONS.search(ast.unparse(call))
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        caught = ast.unparse(node.type) if node.type else ""
        if caught not in {"ImportError", "ModuleNotFoundError"}:
            lines.update(call.lineno for call in _skip_calls(node, _SKIPS_IN_HANDLER))
    return sorted(lines)


@pytest.mark.parametrize(
    "old_pattern",
    [
        "try:\n    go()\nexcept Exception as e:\n    pytest.skip(f'no daemon {e}')\n",
        "try:\n    go()\nexcept (ImportError, Exception):\n    pytest.skip('not installed')\n",
        "if run.returncode != 0:\n    pytest.skip(f'cannot start registry:2: {run.stderr}')\n",
        "if run.returncode != 0:\n    skip('is not available locally')\n",
    ],
)
def test_the_guard_catches_the_old_patterns(old_pattern: str) -> None:
    assert _offenders(old_pattern)


def test_no_docker_test_skips_for_a_start_failure() -> None:
    offenders: list[str] = []
    for path in sorted(TESTS.rglob("*.py")):
        if path.name in {"_docker_image.py", Path(__file__).name}:
            continue
        source = path.read_text(encoding="utf-8")
        if not any(mark in source for mark in ("testcontainers", '"docker"', "rate_limited")):
            continue
        offenders += [f"{path.relative_to(TESTS)}:{line}" for line in _offenders(source)]
    assert offenders == []


@pytest.mark.parametrize("stage", ["start", "ready"])
def test_an_interrupted_start_stops_the_container_and_stays_an_interrupt(
    daemon, stage: str
) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    box = _FakeHandle()

    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    if stage == "start":
        box.start = lambda: (box.calls.append("start"), interrupt())  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        with _docker_image.started_container(
            "Postgres", lambda: box, interrupt if stage == "ready" else None
        ):
            pytest.fail("the body must not run")
    assert box.calls == ["start", "stop"]


def test_no_daemon_skips_through_started_container_after_stopping(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(False)
    box = _FakeHandle("start")
    with pytest.raises(pytest.skip.Exception, match="no Docker daemon"):
        with _docker_image.started_container("Postgres", lambda: box):
            pytest.fail("the body must not run")
    assert box.calls == ["start", "stop"]


class _PortRace(_FakeHandle):
    image = "postgres:test"

    def __init__(self, errors: list[str]) -> None:
        super().__init__()
        self.errors = errors

    def start(self) -> None:
        self.calls.append("start")
        if self.errors:
            raise RuntimeError(self.errors.pop(0))

    def get_logs(self) -> tuple[bytes, bytes]:
        return b"", b"initdb: error: invalid locale"


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch, daemon) -> list[str]:  # type: ignore[no-untyped-def]
    daemon(True)
    dropped: list[str] = []
    monkeypatch.setattr(_docker_image, "_RETRY_PAUSE_S", 0)
    monkeypatch.setattr(_docker_image, "drop_failed_reaper", lambda: dropped.append("reaper"))
    return dropped


@pytest.mark.parametrize(
    "race", ["bind: address already in use", "Bind for 0.0.0.0:5 failed: port is already allocated"]
)
def test_a_port_race_is_retried(quick: list[str], race: str) -> None:
    errors = [race, race]
    boxes: list[_PortRace] = []

    def create() -> _PortRace:
        boxes.append(_PortRace(errors))
        return boxes[-1]

    with _docker_image.started_container("Postgres", create) as got:
        assert got is boxes[-1]
    assert [b.calls for b in boxes] == [["start", "stop"]] * 3
    assert quick == ["reaper", "reaper"]


def test_a_port_race_that_persists_is_a_failure(quick: list[str]) -> None:
    errors = ["address already in use"] * 9
    with fails("address already in use"):
        with _docker_image.started_container("Postgres", lambda: _PortRace(errors)):
            pytest.fail("the body must not run")
    assert len(errors) == 6, "three attempts"


def test_any_other_error_is_not_retried(quick: list[str]) -> None:
    errors = ["no such image"] * 3
    with fails("no such image"):
        with _docker_image.started_container("Postgres", lambda: _PortRace(errors)):
            pytest.fail("the body must not run")
    assert len(errors) == 2 and quick == []


def test_the_failure_names_the_image_and_shows_the_container_log(quick: list[str]) -> None:
    with fails("image postgres:test") as _:
        with _docker_image.started_container("Postgres", lambda: _PortRace(["exit 137"])):
            pytest.fail("the body must not run")
    with fails("initdb: error: invalid locale"):
        with _docker_image.started_container("Postgres", lambda: _PortRace(["exit 137"])):
            pytest.fail("the body must not run")


def test_exception_notes_are_shown(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    error = TimeoutError("did not become ready")
    error.add_note("container log: out of memory")
    with fails("out of memory"):
        _docker_image.container_start_failed("Postgres", error)


@pytest.mark.parametrize(
    "old_pattern",
    [
        "try:\n    go()\nexcept Exception as e:\n    pytest.xfail('docker daemon not reachable')\n",
        "try:\n    go()\nexcept Exception:\n    raise pytest.skip.Exception('not installed')\n",
        "try:\n    go()\nexcept Exception:\n    pytest.importorskip('not installed')\n",
    ],
)
def test_the_guard_catches_other_ways_to_skip(old_pattern: str) -> None:
    assert _offenders(old_pattern)


@pytest.mark.container
def test_a_reaper_left_behind_by_a_failed_start_is_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its fixed name would turn the retry into a name conflict.

    The test makes its own precondition, a process whose reaper never started, so it
    runs in any order: an earlier container test leaves the real reaper on the class.
    A session id of its own keeps the stale name, and the removal, away from that one.
    """
    docker = pytest.importorskip("docker")
    pytest.importorskip("testcontainers")
    if not _docker_image.docker_daemon_answers():
        pytest.skip("docker daemon not reachable")
    from testcontainers.core import labels
    from testcontainers.core.config import testcontainers_config
    from testcontainers.core.container import Reaper

    for attribute in ("_instance", "_container", "_socket"):
        monkeypatch.setattr(Reaper, attribute, None)
    monkeypatch.setattr(labels, "SESSION_ID", str(uuid.uuid4()))
    client = docker.from_env()
    name = f"testcontainers-ryuk-{labels.SESSION_ID}"
    client.images.pull(testcontainers_config.ryuk_image)
    stale = client.containers.create(testcontainers_config.ryuk_image, name=name,
                                     labels={"nf-test": uuid.uuid4().hex})
    try:
        _docker_image.drop_failed_reaper()
        assert not client.containers.list(all=True, filters={"name": name})
    finally:
        with __import__("contextlib").suppress(Exception):
            stale.remove(force=True)


def test_a_reaper_that_started_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Removing a live reaper would leave the session's containers unwatched."""
    docker = pytest.importorskip("docker")
    pytest.importorskip("testcontainers")
    from testcontainers.core.container import Reaper

    live, daemon_calls = object(), []
    monkeypatch.setattr(Reaper, "_instance", live)
    monkeypatch.setattr(docker, "from_env", lambda **_: daemon_calls.append(1))
    _docker_image.drop_failed_reaper()
    assert Reaper._instance is live
    assert daemon_calls == []


@pytest.mark.parametrize(("required", "code"), [("1", 4), ("", 0)])
def test_ci_can_require_the_daemon(required: str, code: int) -> None:
    """Fixtures skip without a daemon. Where Docker is required, the run stops instead."""
    env = {**os.environ, "NOVA_REQUIRE_DOCKER": required, "DOCKER_HOST": "tcp://127.0.0.1:1"}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "--no-cov",
         "-p", "no:cacheprovider", str(Path(__file__))],
        env=env, capture_output=True, text=True, timeout=300, cwd=TESTS.parent,
    )
    assert run.returncode == code, run.stdout[-2000:] + run.stderr[-2000:]
    assert ("NOVA_REQUIRE_DOCKER" in run.stderr) is bool(required)
