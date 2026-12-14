"""Skip a live-Docker test when the registry will not give us its base image.

GitHub-hosted runners pull anonymously from Docker Hub, which rate-limits per IP
(``toomanyrequests: You have reached your unauthenticated pull rate limit``). On
2026-10-09 that failed five live tests in the ``unit`` job although nothing in the
code had changed. A rate-limited pull means "the image is unavailable", which is the
same situation as "no Docker": the test cannot run here. Anything else — a typo in the
image name, an auth failure, a docker run that fails — is NOT skipped.
"""

from __future__ import annotations

import contextlib
import functools
import subprocess
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, NoReturn, TypeVar

import pytest

_RATE_LIMIT_SIGNATURES = ("toomanyrequests", "rate limit")
#: Docker picked a host port that something else took first: transient, worth another try.
_PORT_RACE_SIGNATURES = ("address already in use", "port is already allocated")
_START_ATTEMPTS = 3
_RETRY_PAUSE_S = 1.0


@functools.lru_cache(maxsize=None)
def _image_unavailable_reason(image: str) -> str | None:
    """None if *image* is local or pullable; else the rate-limit message."""
    try:
        have = subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True, timeout=30
        )
        if have.returncode == 0:
            return None
        pull = subprocess.run(
            ["docker", "pull", "--quiet", image], capture_output=True, timeout=300
        )
    except (OSError, subprocess.TimeoutExpired):
        return None  # let the test itself report what is wrong
    if pull.returncode == 0:
        return None
    text = (pull.stderr + pull.stdout).decode(errors="replace").lower()
    if any(sig in text for sig in _RATE_LIMIT_SIGNATURES):
        return f"docker registry rate limit: cannot pull {image}"
    return None


def skip_if_image_rate_limited(image: str) -> None:
    """Call from a fixture or test after the daemon is known to be reachable."""
    reason = _image_unavailable_reason(image)
    if reason is not None:
        pytest.skip(reason)


def docker_daemon_answers() -> bool:
    """Whether the daemon testcontainers would use answers a ping."""
    try:
        import docker

        client = docker.from_env(timeout=5)
        try:
            return bool(client.ping())
        finally:
            client.close()
    except Exception:  # no SDK, no socket, refused, timed out: all "no daemon"
        return False


def drop_failed_reaper() -> None:
    """Remove the testcontainers reaper a failed start left behind.

    The reaper has a fixed name per session, so a retry would otherwise end in a name
    conflict. A reaper that started is left alone.
    """
    with contextlib.suppress(Exception):  # best effort: the retry reports what is wrong
        import docker
        from testcontainers.core.container import Reaper
        from testcontainers.core.labels import SESSION_ID

        if Reaper._instance is not None:
            return
        Reaper.delete_instance()
        client = docker.from_env(timeout=30)
        try:
            client.containers.get(f"testcontainers-ryuk-{SESSION_ID}").remove(force=True)
        finally:
            client.close()


def _error_text(error: object) -> str:
    """The error with its type and notes; testcontainers attaches logs as a note."""
    if not isinstance(error, BaseException):
        return str(error)
    notes = "\n".join(getattr(error, "__notes__", ()))
    return f"{type(error).__name__}: {error}" + (f"\n{notes}" if notes else "")


def container_start_failed(what: str, error: object, context: str = "") -> NoReturn:
    """Call when a test container did not start.

    Skips only for a reason outside the code: no daemon, or a registry rate limit.
    Anything else fails, so a green run cannot hide tests that never ran.
    *context* (image, container log) is shown but never decides the outcome.
    """
    # Classify the whole error; show only its end.
    text = _error_text(error)
    detail = f"{what} did not start: {text[-2000:]}{context}"
    if any(sig in text.lower() for sig in _RATE_LIMIT_SIGNATURES):
        pytest.skip(f"docker registry rate limit; {detail}")
    if not docker_daemon_answers():
        pytest.skip(f"no Docker daemon; {detail}")
    pytest.fail(f"{detail} (the Docker daemon answers)", pytrace=False)


_C = TypeVar("_C", bound=Any)


@contextmanager
def started_container(
    what: str,
    create: Callable[[], _C],
    ready: Callable[[_C], None] | None = None,
) -> Iterator[_C]:
    """Create, start and wait for a container; stop it afterwards.

    Only getting it ready goes through :func:`container_start_failed`. An error in the
    ``with`` body propagates as itself, and a container that does not stop is a warning:
    neither means the tests did not run.
    """
    for attempt in range(1, _START_ATTEMPTS + 1):
        container: _C | None = None
        try:
            container = create()
            container.start()
            if ready is not None:
                ready(container)
            break
        except BaseException as exc:  # an interrupt must not leave the container running
            context = "" if container is None else _container_context(container)
            if container is not None:
                _stop_container(what, container)
            if not isinstance(exc, Exception):
                raise
            raced = any(sig in str(exc).lower() for sig in _PORT_RACE_SIGNATURES)
            if not raced or attempt == _START_ATTEMPTS:
                container_start_failed(what, exc, context)
            warnings.warn(f"{what}: port race, attempt {attempt}: {exc}", stacklevel=2)
            drop_failed_reaper()
            time.sleep(_RETRY_PAUSE_S * attempt)
    try:
        yield container
    finally:
        _stop_container(what, container)


def _container_context(container: Any) -> str:
    """Image and end of the log, read before the container is removed."""
    image = getattr(container, "image", None)
    context = f"\nimage {image}" if image else ""
    with contextlib.suppress(Exception):  # a container that never ran has no log
        log = b"".join(container.get_logs()).decode(errors="replace").strip()
        if log:
            context += f"\ncontainer log (end):\n{log[-1500:]}"
    return context


def _stop_container(what: str, container: Any) -> None:
    try:
        container.stop()
    except Exception as exc:  # teardown must not rewrite the outcome of the tests
        warnings.warn(f"{what} did not stop: {exc}", stacklevel=2)
