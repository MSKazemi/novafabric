"""Pull a live-Docker test's image before it runs, and skip on a registry rate limit.

Images are pulled lazily, on first use, with bounded retries, so each CI shard pulls only
what it runs; the last failure prints what docker said. Every ``docker run`` goes through
:func:`run_docker` and every testcontainer through :func:`started_container`
(``tests/docs/test_test_docker_calls_pull_first.py``).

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
#: ``docker run`` exits with this when docker failed, not the program in the container.
_RUN_FAILED = 125
_START_ATTEMPTS = 3
_RETRY_PAUSE_S = 1.0
_PULL_ATTEMPTS = 3
_PULL_PAUSE_S = 2.0
#: One try, and all tries together: a hung pull leaves time for another.
_PULL_TIMEOUT_S = 150.0
_PULL_BUDGET_S = 300.0


#: How much of a failed command's stderr the error message carries.
_STDERR_TAIL = 4000


class DockerCommandError(subprocess.CalledProcessError):
    """A failed ``docker`` call whose message carries the end of its stderr.

    ``CalledProcessError`` keeps stderr as an attribute but leaves it out of ``str()``, so
    a failed buildx or registry step showed only "returned non-zero exit status 1".
    """

    def __str__(self) -> str:
        tail = (self.stderr or "").strip()[-_STDERR_TAIL:]
        return f"{super().__str__()}\nstderr:\n{tail}" if tail else super().__str__()


def _is_port_race(text: str) -> bool:
    return any(sig in text.lower() for sig in _PORT_RACE_SIGNATURES)


def _lost_the_port(verb: str, res: subprocess.CompletedProcess[str]) -> bool:
    """Whether a ``run`` or ``start`` failed only because its host port was taken."""
    failed = res.returncode == _RUN_FAILED if verb == "run" else res.returncode != 0
    return verb in ("run", "start") and failed and _is_port_race(res.stderr)


def run_docker(
    *args: str, timeout: int, check: bool = True, image: str | None = None
) -> subprocess.CompletedProcess[str]:
    """``docker <args>``; a failure that is checked for names docker's stderr.

    ``run`` and ``create`` must say which *image* they use: it is pulled, with retries, first.
    A ``run`` or ``start`` that loses the race for its host port is tried again.
    """
    if args[0] in ("run", "create"):
        if image is None or image not in args:
            raise ValueError(f"`docker {args[0]}` needs image=<the image it runs>, to pull it")
        skip_if_image_rate_limited(image)
    for attempt in range(1, _START_ATTEMPTS + 1):
        res = subprocess.run(  # noqa: S603, S607 - fixed argv, no shell
            ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
        )
        if not _lost_the_port(args[0], res) or attempt == _START_ATTEMPTS:
            break
        warnings.warn(
            f"docker {args[0]}: port race, attempt {attempt}: {res.stderr.strip()}", stacklevel=2
        )
        _remove_unstarted(args, image, timeout)
        time.sleep(_RETRY_PAUSE_S * attempt)
    if check and res.returncode != 0:
        raise DockerCommandError(res.returncode, res.args, res.stdout, res.stderr)
    return res


def _remove_unstarted(args: tuple[str, ...], image: str | None, timeout: int) -> None:
    """Remove the container a failed ``run --name`` left, or the next one cannot use the name."""
    if args[0] != "run" or image is None:
        return
    options = args[: args.index(image)]  # what follows the image is the container's command
    if "--name" in options:
        name = options[options.index("--name") + 1]
        subprocess.run(  # noqa: S603, S607 - fixed argv, no shell
            ["docker", "rm", "-f", name], capture_output=True, timeout=timeout, check=False
        )


@functools.lru_cache(maxsize=None)
def _image_unavailable_reason(image: str) -> str | None:
    """None if *image* is local or pullable; else the rate-limit message.

    A pull that fails for another reason is tried again, and the last error is warned: the
    test then fails, or not, by itself.
    """
    try:
        have = subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return None  # let the test itself report what is wrong
    if have.returncode == 0:
        return None
    deadline = time.monotonic() + _PULL_BUDGET_S
    error = ""
    for attempt in range(1, _PULL_ATTEMPTS + 1):
        left = max(1.0, min(_PULL_TIMEOUT_S, deadline - time.monotonic()))
        try:
            pull = subprocess.run(
                ["docker", "pull", "--quiet", image], capture_output=True, timeout=left
            )
        except OSError:
            return None
        except subprocess.TimeoutExpired:
            error = f"timed out after {left:.0f} s"
        else:
            if pull.returncode == 0:
                return None
            error = (pull.stderr + pull.stdout).decode(errors="replace").strip()
            if any(sig in error.lower() for sig in _RATE_LIMIT_SIGNATURES):
                # Not retried: every try counts against the limit.
                return f"docker registry rate limit: cannot pull {image}"
        if attempt == _PULL_ATTEMPTS or time.monotonic() >= deadline:
            break
        time.sleep(_PULL_PAUSE_S * attempt)
    warnings.warn(
        f"docker pull {image} failed after {attempt} attempts: {error[-2000:]}", stacklevel=3
    )
    return None


def skip_if_image_rate_limited(image: str) -> None:
    """Pull *image* before a test runs it; call once the daemon is known to be reachable."""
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
            built = create()
            _pull_before_start(built)
            container = built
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
            raced = _is_port_race(str(exc))
            if not raced or attempt == _START_ATTEMPTS:
                container_start_failed(what, exc, context)
            warnings.warn(f"{what}: port race, attempt {attempt}: {exc}", stacklevel=2)
            drop_failed_reaper()
            time.sleep(_RETRY_PAUSE_S * attempt)
    try:
        yield container
    finally:
        _stop_container(what, container)


def _pull_before_start(container: Any) -> None:
    """A testcontainer pulls inside ``start()``, once and unexplained; do it here first."""
    image = getattr(container, "image", None)
    if not isinstance(image, str):
        return
    with contextlib.suppress(ImportError):
        from testcontainers.core.config import testcontainers_config

        if not testcontainers_config.ryuk_disabled:  # the reaper starts with the first one
            skip_if_image_rate_limited(testcontainers_config.ryuk_image)
    skip_if_image_rate_limited(image)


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
