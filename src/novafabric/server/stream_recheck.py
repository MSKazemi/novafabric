"""Re-check the credential on the long-lived streams of ``novafabric server``.

The rule is ``nova serve``'s (:mod:`novafabric.serve.stream_guard`): every
``NOVA_SERVE_STREAM_RECHECK_SECONDS`` (default 15, at most 30), and at once when
a request to this process changes who may do what. A change made elsewhere (the
CLI, another worker) is picked up at the next interval. "Still good" means what
a new request would mean: the whole of :func:`~novafabric.server.auth.verify_token`
and the route's role.

The check reads SQLite (API keys, role bindings), so it runs in a worker thread, off the
event loop that serves every other request, and is given :data:`_RECHECK_TIMEOUT_S` to
answer: one that does not is a failed check, and ends the stream as a refusal does.

A thread cannot be interrupted, so a re-check that timed out keeps running until its read
returns. These threads are therefore bounded at :data:`_RECHECK_THREADS` and are not taken
from the pool the sync endpoints use. A re-check that finds all of them busy does not wait: it
counts as timed out, so a stalled database ends streams instead of piling up threads.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncGenerator, AsyncIterator

from fastapi import Request

from novafabric.server.auth import verify_token
from novafabric.server.rbac import Role, check_role

logger = logging.getLogger(__name__)

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: How long one re-check may take before it counts as failed. Well under the shortest
#: interval worth setting, so a stuck read ends the stream within about one interval.
_RECHECK_TIMEOUT_S = 5.0
#: At most this many re-check threads exist at once, running or abandoned.
_RECHECK_THREADS = 4
#: One slot per thread, taken before it starts and given back by the thread when it ends,
#: not when the caller stops waiting for it. (A thread pool's limiter is given back on
#: cancellation, so it would not count an abandoned thread.)
_slots = threading.BoundedSemaphore(_RECHECK_THREADS)


def _check(request: Request, minimum: Role) -> None:
    """The re-check, run in a thread of its own.

    ``verify_token`` is a coroutine, because the OIDC path awaits a key fetch, and it is
    the dependency every route shares, so the re-check calls it rather than a copy of it.
    A coroutine needs a loop to run on: this thread has its own, so the reads it makes
    inline (SQLite) block this thread and not the server's loop.
    """

    async def check() -> None:
        check_role(request, await verify_token(request), minimum)

    asyncio.run(check())


class _Busy(Exception):
    """Every re-check thread is taken: a failed check, without waiting."""


async def _run_in_thread(request: Request, minimum: Role) -> None:
    """Run :func:`_check` in a new thread, never waiting for a slot; raise what it raises."""
    if not _slots.acquire(blocking=False):
        raise _Busy
    loop = asyncio.get_running_loop()
    done: asyncio.Future[BaseException | None] = loop.create_future()

    def settle(outcome: BaseException | None) -> None:
        if not done.done():  # the caller stopped waiting
            done.set_result(outcome)

    def run() -> None:
        outcome: BaseException | None = None
        try:
            _check(request, minimum)
        except BaseException as exc:  # noqa: BLE001 — handed to the caller
            outcome = exc
        finally:
            _slots.release()
        with contextlib.suppress(RuntimeError):  # the loop is closed: nobody is waiting
            loop.call_soon_threadsafe(settle, outcome)

    try:
        threading.Thread(target=run, name="stream-recheck", daemon=True).start()
    except BaseException:
        _slots.release()
        raise
    outcome = await done
    if outcome is not None:
        raise outcome


def guard_stream(
    request: Request, body: AsyncIterator[str], minimum: Role
) -> AsyncGenerator[str, None]:
    """*body*, ended once *request*'s credential would no longer be let in."""

    async def still_allowed() -> bool:
        try:
            # On timeout the thread is left to finish (it cannot be interrupted); the stream
            # does not wait for it.
            await asyncio.wait_for(_run_in_thread(request, minimum), timeout=_RECHECK_TIMEOUT_S)
        except (TimeoutError, _Busy) as exc:
            if isinstance(exc, _Busy):
                logger.warning(
                    "ending a stream: re-check timed out (all %d re-check threads are busy)",
                    _RECHECK_THREADS,
                )
            else:
                logger.warning(
                    "ending a stream: re-check timed out after %.0f s", _RECHECK_TIMEOUT_S
                )
            return False
        except Exception as exc:  # noqa: BLE001 — refused or unanswerable: end the stream
            logger.info("ending a stream: re-check failed (%s)", type(exc).__name__)
            return False
        return True

    guarded: AsyncGenerator[str, None] = request.app.state.stream_guard.guard(body, still_allowed)
    return guarded


async def recheck_streams_on_write(request: Request) -> AsyncGenerator[None, None]:
    """Router dependency: after a successful write, open streams re-check at once.

    For the routers whose writes change credentials, roles or memberships.
    """
    yield  # a handler that raises skips the wake
    if request.method not in _READ_METHODS:
        request.app.state.stream_guard.wake()
