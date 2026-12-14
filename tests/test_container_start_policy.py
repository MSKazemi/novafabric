"""A container that fails to start is a failure, not a quiet skip.

A shared Postgres container once failed to start in a release-gate run and 68 tests
skipped with the run still green: the fixture turned every exception into
``pytest.skip``. Skipping stays right for reasons outside the code: no Docker daemon,
or a registry rate limit.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import _docker_image
import pytest

TESTS = Path(__file__).parent


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    def _set(answers: bool) -> None:
        monkeypatch.setattr(_docker_image, "docker_daemon_answers", lambda: answers)

    return _set


def test_a_start_failure_with_a_daemon_is_a_failure(daemon) -> None:  # type: ignore[no-untyped-def]
    daemon(True)
    with pytest.raises(pytest.fail.Exception) as caught:
        _docker_image.container_start_failed("Postgres", RuntimeError("port never opened"))
    assert "Postgres" in str(caught.value) and "port never opened" in str(caught.value)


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

    with pytest.raises(pytest.fail.Exception, match=f"boom on {stage}"):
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


def _skip_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) in {"pytest.skip", "skip"}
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
            lines.update(call.lineno for call in _skip_calls(node))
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
