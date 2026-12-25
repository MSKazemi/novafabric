"""One dashboard-audit record per call of a state-changing route, written around its handler.

``@record_call(action, describe)`` goes between the route decorator and the handler::

    record_call = mutation_recorder(verify_token)

    @app.post("/api/kg/ingest")
    @record_call("kg_ingest", lambda call: ({...}, ["nova", "kg", "ingest"]))
    async def endpoint(body: ...) -> ...:

A refusal, an error and a body saying ``ok: false`` are recorded as ``error``.
The route acts only when the log can be appended to (503 otherwise). A record that
fails after all leaves the answer as it is, with ``audit_recorded: false``.

``@record_refusal(action, describe)`` is for a handler that writes its own records.
It adds one only when a call was refused or failed and the handler wrote none. The
same two rules hold for the handler's records: 503 before acting when the log cannot
be written, and ``audit_recorded: false`` when one fails afterwards.

*describe* names what the call was about, in identifiers only: never a secret, a
key path or the content of a request. A value that is not text, a number or a flag
is left out of it (:func:`named`).
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractContextManager, ExitStack, nullcontext
from typing import Any, Literal

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse, Response

from novafabric._command_line import join_words
from novafabric.serve import audit, token_store

logger = logging.getLogger(__name__)

#: The 503 of a call whose outcome could not be recorded.
UNWRITABLE = "the dashboard audit log cannot be written, so nothing was done"
#: The 503 of a credential whose issue could not be recorded.
NOT_HANDED_OUT = "the token could not be recorded in the dashboard audit log, so it was not issued"

Call = Mapping[str, Any]
#: ``describe(call) -> (args, command line)``; an empty command line when there is none.
#: A command line given as text is recorded as it is.
Describe = Callable[[Call], tuple[dict[str, Any], list[str] | str]]
Endpoint = Callable[..., Awaitable[Any]]


def named(source: object, *names: str) -> dict[str, Any]:
    """The plain values of *names* in *source*; whatever else was sent is left out."""
    if not isinstance(source, Mapping):
        return {}
    return {n: v for n in names if isinstance(v := source.get(n), (str, int, float))}


def sent(call: Call, name: str) -> str:
    """Body field *name* of *call* when it is text, else empty."""
    value = named(call.get("body"), name).get(name)
    return value if isinstance(value, str) else ""


def counted(source: object, *names: str) -> dict[str, int]:
    """How many entries each list *name* of *source* holds, never what they are."""
    if not isinstance(source, Mapping):
        return {}
    return {f"{n}_count": len(v) for n in names if isinstance(v := source.get(n), list)}


def of_field(field: str, *command: str, flag: str = "") -> Describe:
    """Record body field *field* and end *command* with it, after *flag* when given."""

    def describe(call: Call) -> tuple[dict[str, Any], list[str]]:
        value = sent(call, field)
        last = [flag, value] if flag else [value]
        return named(call.get("body"), field), [*command, *(last if value else [])]

    return describe


def of_command(*command: str) -> Describe:
    """Record no argument, only *command*."""
    return lambda call: ({}, list(command))


def _failure_of(answer: object) -> str | None:
    """Why a body that was answered reports failure, or None."""
    if not isinstance(answer, Mapping) or answer.get("ok") is not False:
        return None
    for key in ("error", "detail", "note", "summary", "message"):
        if isinstance(text := answer.get(key), str) and text.strip():
            return text
    return "the server reported a failure (ok: false)"


def hold_room() -> ExitStack:
    """Room for the call's record, or the 503 that leaves the action undone."""
    held = ExitStack()
    try:
        held.enter_context(audit.room())
    except (OSError, ValueError) as exc:
        logger.error("dashboard audit: the log cannot be written (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail=UNWRITABLE) from None
    return held


def write_record(*, action: str, **record: Any) -> bool:
    """Append the record of a call that has its outcome. False when not written.

    Never raises, and logs no value: the message of an error may quote one.
    """
    try:
        audit.append(action=action, **record)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "dashboard audit: the record of a %s call was not written (%s)",
            action,
            type(exc).__name__,
        )
        return False
    return True


def withdraw_unrecorded(token_digest: str) -> None:
    """Refuse to hand out a new credential whose record was not written."""
    if not audit.record_lost():
        return
    try:
        token_store.revoke_digest(token_digest)
    except (OSError, ValueError) as exc:  # nobody holds the token: only its digest is kept
        logger.error("dashboard audit: an unissued token is still listed (%s)", type(exc).__name__)
    raise HTTPException(status_code=503, detail=NOT_HANDED_OUT)


def _unrecorded(answer: Any) -> Any:
    """*answer* saying that its record was not written."""
    if isinstance(answer, Mapping):
        return {**answer, "audit_recorded": False}
    if isinstance(answer, JSONResponse):
        body = json.loads(bytes(answer.body))
        if isinstance(body, dict):
            answer.body = answer.render({**body, "audit_recorded": False})
            answer.headers["content-length"] = str(len(answer.body))
    return answer


def _confirmed(body: object) -> bool:
    """True when the request body carries ``confirmed: true``."""
    if isinstance(body, Mapping):
        return body.get("confirmed") is True
    return getattr(body, "confirmed", None) is True


def _command_line(command: list[str] | str) -> str:
    return command if isinstance(command, str) else join_words(command)


def _with_actor(
    recorded: Callable[..., Any], endpoint: Endpoint, authenticate: Callable[..., Any]
) -> None:
    """Show FastAPI *endpoint*'s parameters and the ``audit_actor`` dependency."""
    signature = inspect.signature(endpoint)
    actor = inspect.Parameter(
        "audit_actor",
        inspect.Parameter.KEYWORD_ONLY,
        default=Depends(authenticate),
        annotation=str,
    )
    recorded.__signature__ = signature.replace(  # type: ignore[attr-defined]
        parameters=[*signature.parameters.values(), actor]
    )


def mutation_recorder(
    authenticate: Callable[..., Any],
) -> Callable[..., Callable[[Endpoint], Endpoint]]:
    """The decorator for one app; *authenticate* is its token dependency."""

    def record_call(
        action: str, describe: Describe, *, confirmed: bool = False, keep: tuple[str, ...] = ()
    ) -> Callable[[Endpoint], Endpoint]:
        """*confirmed*: a request without ``confirmed: true`` attempts nothing and is not
        recorded. *keep* names answer fields to record, such as a new version number."""

        def wrap(endpoint: Endpoint) -> Endpoint:
            @functools.wraps(endpoint)
            async def recorded(*, audit_actor: str, **call: Any) -> Any:
                if confirmed and not _confirmed(call.get("body")):
                    return await endpoint(**call)  # the handler refuses it
                args, command = describe(call)

                def record(error: str | None, extra: dict[str, Any] | None = None) -> bool:
                    return write_record(
                        action=action,
                        args=args,
                        cli_equivalent=_command_line(command),
                        actor_token_fp=audit_actor,
                        result="error" if error else "ok",
                        error=error,
                        extra=extra or None,
                    )

                held = hold_room()
                try:
                    with held:
                        answer = await endpoint(**call)
                except HTTPException as exc:
                    record(str(exc.detail))  # a text already answered to the caller
                    raise
                except BaseException as exc:
                    # The type only: the message of an unexpected error may quote anything.
                    record(type(exc).__name__)
                    raise
                written = record(_failure_of(answer), named(answer, *keep))
                if not written and isinstance(answer, Mapping):
                    return {**answer, "audit_recorded": False}
                return answer

            _with_actor(recorded, endpoint, authenticate)
            recorded.__audit_action__ = action  # type: ignore[attr-defined]
            return recorded

        return wrap

    return record_call


def _refusal_of(answer: object) -> tuple[int | None, str | None]:
    """The status and the reason of an answer that reports a refusal, or (None, None)."""
    if not isinstance(answer, Response):
        return None, _failure_of(answer)
    if answer.status_code < 400:
        return None, None
    try:
        body = json.loads(bytes(answer.body))
    except ValueError:
        body = None
    for key in ("detail", "error"):
        if isinstance(body, Mapping) and isinstance(text := body.get(key), str) and text.strip():
            return answer.status_code, text
    return answer.status_code, f"refused with HTTP {answer.status_code}"


def refusal_recorder(
    authenticate: Callable[..., Any],
) -> Callable[..., Callable[[Endpoint], Endpoint]]:
    """:func:`mutation_recorder` for the handlers that write their own records."""

    def record_refusal(
        action: str | Callable[[Call], str | None],
        describe: Describe,
        *,
        confirmed: bool = False,
        also: tuple[str, ...] = (),
        say: Callable[[int, str], str] | None = None,
        named_as: Callable[[int | None], tuple[str, str]] | None = None,
        about: Callable[[Call, str], dict[str, Any]] | None = None,
        unrecordable: Literal["refuse", "act", "handler"] = "refuse",
    ) -> Callable[[Endpoint], Endpoint]:
        """Record a refused or failed call for which the handler wrote no record.

        Args:
            action: the handler's action name, or a function of the call; None when the
                call names no action.
            also: other names under which the handler records this call. A refused
                scope (``authz.denied``) always counts.
            say: ``say(status, detail)``, for a route whose refusal texts quote the request.
            named_as: ``named_as(status) -> (action, result)``, where a refusal and a
                failure have their own names.
            about: ``about(call, actor)``, further fields of the record.
            unrecordable: what the route does when the log cannot take its record.
                ``refuse``: 503 before acting. ``act``: it takes access away, so it
                goes ahead. ``handler``: the handler deals with it itself.
        """

        def wrap(endpoint: Endpoint) -> Endpoint:
            @functools.wraps(endpoint)
            async def recorded(*, audit_actor: str, **call: Any) -> Any:
                if confirmed and not _confirmed(call.get("body")):
                    return await endpoint(**call)  # the handler refuses it
                name = action(call) if callable(action) else action
                if name is None:
                    return await endpoint(**call)

                def record(status: int | None, reason: str) -> bool:
                    """False when the record was due and could not be written."""
                    if {name, *also, "authz.denied"} & set(written):
                        return True
                    recorded_as, result = named_as(status) if named_as else (name, "error")
                    try:
                        args, command = describe(call)
                        further = about(call, audit_actor) if about else {}
                    except Exception as exc:  # noqa: BLE001 — the refusal is answered as it is
                        logger.warning(
                            "dashboard audit: a refused %s was not described: %s",
                            recorded_as,
                            type(exc).__name__,
                        )
                        args, command, further = {}, "", {}
                    return write_record(
                        action=recorded_as,
                        args=args,
                        cli_equivalent=_command_line(command),
                        actor_token_fp=audit_actor,
                        result=result,
                        error=say(status, reason) if say and status else reason,
                        **further,
                    )

                held = hold_room() if unrecordable == "refuse" else ExitStack()
                kept: AbstractContextManager[list[str]] = (
                    nullcontext([]) if unrecordable == "handler" else audit.keeping_answers()
                )
                with held, audit.noting_writes() as written:
                    try:
                        with kept as lost:
                            answer = await endpoint(**call)
                    except HTTPException as exc:
                        record(exc.status_code, str(exc.detail))
                        raise
                    except BaseException as exc:
                        record(None, type(exc).__name__)
                        raise
                    status, reason = _refusal_of(answer)
                    missing = bool(lost) if reason is None else not record(status, reason)
                    return _unrecorded(answer) if missing else answer

            _with_actor(recorded, endpoint, authenticate)
            recorded.__audit_backstop__ = True  # type: ignore[attr-defined]
            return recorded

        return wrap

    return record_refusal
