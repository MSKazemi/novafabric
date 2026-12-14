"""Skip a live-Docker test when the registry will not give us its base image.

GitHub-hosted runners pull anonymously from Docker Hub, which rate-limits per IP
(``toomanyrequests: You have reached your unauthenticated pull rate limit``). On
2026-10-09 that failed five live tests in the ``unit`` job although nothing in the
code had changed. A rate-limited pull means "the image is unavailable", which is the
same situation as "no Docker": the test cannot run here. Anything else — a typo in the
image name, an auth failure, a docker run that fails — is NOT skipped.
"""

from __future__ import annotations

import functools
import subprocess
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, NoReturn, TypeVar

import pytest

_RATE_LIMIT_SIGNATURES = ("toomanyrequests", "rate limit")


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


def container_start_failed(what: str, error: object) -> NoReturn:
    """Call when a test container did not start.

    Skips only for a reason outside the code: no daemon, or a registry rate limit.
    Anything else fails, so a green run cannot hide tests that never ran.
    """
    # Classify the whole message; show only its end.
    detail = f"{what} did not start: {str(error)[-2000:]}"
    if any(sig in str(error).lower() for sig in _RATE_LIMIT_SIGNATURES):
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
    container: _C | None = None
    try:
        container = create()
        container.start()
        if ready is not None:
            ready(container)
    except BaseException as exc:  # an interrupt must not leave the container running
        if container is not None:
            _stop_container(what, container)
        if not isinstance(exc, Exception):
            raise
        container_start_failed(what, exc)
    try:
        yield container
    finally:
        _stop_container(what, container)


def _stop_container(what: str, container: Any) -> None:
    try:
        container.stop()
    except Exception as exc:  # teardown must not rewrite the outcome of the tests
        warnings.warn(f"{what} did not stop: {exc}", stacklevel=2)
