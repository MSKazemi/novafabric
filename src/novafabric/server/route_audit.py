"""One audit record per completed call of a state-changing ``nova server`` route.

``@audited(action, ...)`` goes between the route decorator and the handler. The rules are
those of the dashboard routes (:mod:`novafabric.serve.mutation_audit`):

* the route acts only when its log can be written, else it answers 503;
* a record lost after it acted leaves the answer as it is, with ``audit_recorded: false``;
* a call that takes access away goes ahead whatever the log says;
* a new credential whose record was not written is not handed out: it is withdrawn, or
  the answer names what is still live (:func:`issued`).

With ``operation`` the decorator writes the record, in the dashboard audit log, from what
the handler :func:`note`\\ s. Without it the handler, or the store it calls, writes the
record and the decorator only holds these rules.

A record names identifiers only: never a secret, a code, an assertion or what the request
held. A refused or failed call is recorded by its error code, never by its message, which
may quote the request.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from novafabric._command_line import join_words
from novafabric.audit import AuditEventType, AuditLog, audit_room, resolve_audit_log_path
from novafabric.serve import audit
from novafabric.serve.mutation_audit import unrecorded, write_record
from novafabric.server.errors import error_response

logger = logging.getLogger(__name__)

#: The code of the 503 a route answers when its record cannot be written.
UNAVAILABLE_CODE = "audit_unavailable"
UNWRITABLE = "the audit log cannot be written, so nothing was done"
NOT_ISSUED = "the new credential could not be recorded in the audit log, so it was not issued"
#: A new credential whose record was lost: taken back, or still live and named.
WITHDRAWN_CODE = "credential_withdrawn"
NOT_WITHDRAWN_CODE = "credential_not_withdrawn"
#: Says that a record was lost, on an answer that has no body to say it.
AUDIT_HEADER = "X-NovaFabric-Audit-Recorded"

#: ``dashboard`` and ``chained`` are files that can be checked before a route acts.
#: ``provisioning`` is a table of the database the SCIM change itself is written to, so a
#: database that takes no write refuses the change too.
Log = Literal["dashboard", "chained", "provisioning"]
Endpoint = Callable[..., Awaitable[Any]]

#: What the call in progress has said about itself (:func:`note`).
_noted: ContextVar[dict[str, Any] | None] = ContextVar("server_audit_noted", default=None)


def note(**identifiers: Any) -> None:
    """Name what the recorded call is about. Identifiers only; does nothing outside one."""
    if (noted := _noted.get()) is not None:
        noted.update(identifiers)


class _Placeholders(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def write(
    action: str,
    *,
    operation: str,
    actor: str,
    args: dict[str, Any],
    error: str | None = None,
) -> bool:
    """Append one record to the dashboard audit log. False when it was not written."""
    filled = _Placeholders(args)
    return write_record(
        action=action,
        args=args,
        # A value can come from the request, so each word is quoted for a shell. The
        # words are kept, so the log redacts each one before it is quoted.
        cli_equivalent=join_words(word.format_map(filled) for word in operation.split()),
        actor_token_fp=actor,
        result="error" if error else "ok",
        error=error,
    )


def chained(event: str, *, actor: str, resource_id: str, details: dict[str, Any]) -> None:
    """Append one entry to the hash-chained log for a change that is already made.

    A route that lists ``"chained"`` in its ``logs`` was refused before acting when that
    log could not be written. An entry lost after all never turns the answer into an
    error: it is logged and noted, and :func:`audited` says so or withdraws the new
    credential. *details* holds identifiers only, never a token or a key.
    """
    try:
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType(event),
            actor=actor,
            resource_id=resource_id,
            details=details,
        )
    except Exception as exc:  # noqa: BLE001 — the change stands, whatever went wrong
        if not audit.note_lost(event, exc):
            logger.error("audit: the %s entry was not written (%s)", event, type(exc).__name__)


@dataclass(frozen=True)
class _Issued:
    """A credential one call made, and how to take it back."""

    withdraw: Callable[[], None]
    done: str
    remedy: str
    ids: dict[str, str]


_issued: ContextVar[list[_Issued] | None] = ContextVar("route_audit_issued", default=None)


def issued(withdraw: Callable[[], None], *, done: str, remedy: str, **ids: str) -> None:
    """Name the credential the call in progress made, before its answer hands it out.

    When the record of the call is lost, :func:`audited` calls *withdraw* and answers with
    *ids*: with *done* when that worked, and with *remedy* when the credential stays live.
    """
    if (made := _issued.get()) is not None:
        made.append(_Issued(withdraw, done, remedy, ids))


def _taken_back(action: str, credential: _Issued) -> JSONResponse:
    """The answer in place of a new credential whose record was lost."""
    lost = "the audit log did not take the record of this call"
    try:
        credential.withdraw()
    except Exception as exc:  # noqa: BLE001 — the answer must name what is still live
        logger.error(
            "audit: the unrecorded credential of %s is still live (%s)",
            action,
            type(exc).__name__,
        )
        message = f"{lost}, and the new credential could not be withdrawn: {credential.remedy}"
        return error_response(503, NOT_WITHDRAWN_CODE, message, credential.ids)
    return error_response(503, WITHDRAWN_CODE, f"{lost}, so {credential.done}", credential.ids)


def actor_of(auth: object) -> str:
    """Who a record names: the whole subject of *auth*, never a part of it.

    A part makes different callers look the same. The subject is an identifier, never a
    credential; the dashboard log masks and cuts it as it does ``args``.
    """
    return str(getattr(auth, "subject", "") or "anonymous")


def _actor(call: dict[str, Any]) -> str:
    return actor_of(call.get("auth") or call.get("_auth"))


def _reason(exc: BaseException) -> str:
    """The error code of a refusal or failure, never its message."""
    if isinstance(exc, HTTPException):
        return f"HTTP {exc.status_code}"
    if isinstance(code := getattr(exc, "code", None), str):
        return code
    if isinstance(status := getattr(exc, "status_code", None), int):
        return f"HTTP {status}"
    return type(exc).__name__


@contextmanager
def _room(log: Log) -> Iterator[None]:
    """Check that *log* can be written, and hold space in it meanwhile."""
    if log == "dashboard":
        with audit.room():
            yield
    elif log == "chained":
        with audit_room(resolve_audit_log_path()):
            yield
    else:
        yield


def _said(answer: Any) -> Any:
    """*answer* saying that a record of the call was not written."""
    if isinstance(answer, Response):
        answer.headers[AUDIT_HEADER] = "false"
    return unrecorded(answer)


def audited(
    action: str,
    *,
    operation: str | None = None,
    logs: tuple[Log, ...] = ("dashboard",),
    takes_access_away: bool | Callable[[dict[str, Any]], bool] = False,
    refusals: bool = True,
) -> Callable[[Endpoint], Endpoint]:
    """Hold the audit rules of this module around one route handler.

    Args:
        action: the action name of the record.
        operation: ``"METHOD /path/{name}"``, when the decorator writes the record;
            ``{name}`` is filled from what the handler noted.
        logs: where the records of this call go.
        takes_access_away: a revocation or a stop: it goes ahead although no log can
            be written. Or a function of the call's arguments that says so.
        refusals: record a refused or failed call. False on a route anyone can call
            without a credential, so that such calls cannot fill the log.
    """

    def wrap(endpoint: Endpoint) -> Endpoint:
        @functools.wraps(endpoint)
        async def recorded(*given: Any, **call: Any) -> Any:
            # FastAPI passes everything by name; a direct caller may not.
            held = ExitStack()
            away = takes_access_away(call) if callable(takes_access_away) else takes_access_away
            if not away:
                try:
                    for log in logs:
                        # It syncs a file to disk, so not on the event loop.
                        await run_in_threadpool(held.enter_context, _room(log))
                except (OSError, ValueError) as exc:
                    held.close()
                    logger.error("audit: %s refused, no log (%s)", action, type(exc).__name__)
                    return error_response(503, UNAVAILABLE_CODE, UNWRITABLE)
                except BaseException:
                    held.close()
                    raise

            noted: dict[str, Any] = {}

            def record(error: str | None) -> None:
                if operation is not None and (error is None or refusals):
                    write(
                        action,
                        operation=operation,
                        actor=_actor(call),
                        args=noted,
                        error=error,
                    )

            token = _noted.set(noted)
            made: list[_Issued] = []
            made_token = _issued.set(made)
            try:
                with audit.keeping_answers() as lost:
                    try:
                        with held:
                            answer = await endpoint(*given, **call)
                    except BaseException as exc:
                        record(_reason(exc))
                        raise
                    status = answer.status_code if isinstance(answer, Response) else 200
                    record(f"HTTP {status}" if status >= 400 else None)
                    if not lost:
                        return answer
                    if made and status < 400:
                        return _taken_back(action, made[0])
                    return _said(answer)
            finally:
                _noted.reset(token)
                _issued.reset(made_token)

        recorded.__audit_action__ = action  # type: ignore[attr-defined]  # the guard test
        return recorded

    return wrap
