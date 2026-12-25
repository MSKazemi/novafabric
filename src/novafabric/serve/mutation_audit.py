"""One dashboard-audit record per call of a state-changing route, written around its handler.

``@record_call(action, describe)`` goes between the route decorator and the handler::

    record_call = mutation_recorder(verify_token)

    @app.post("/api/kg/ingest")
    @record_call("kg_ingest", lambda call: ({...}, ["nova", "kg", "ingest"]))
    async def endpoint(body: ...) -> ...:

A refusal, an error and a body saying ``ok: false`` are recorded as ``error``.
The route acts only when the log can be appended to (503 otherwise). A record that
fails after all leaves the answer as it is, with ``audit_recorded: false``.
*describe* names what the call was about, in identifiers only: never a secret, a
key path or the content of a request. A value that is not text, a number or a flag
is left out of it (:func:`named`).
"""

from __future__ import annotations

import functools
import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import ExitStack
from typing import Any

from fastapi import Depends, HTTPException

from novafabric._command_line import join_words
from novafabric.serve import audit

logger = logging.getLogger(__name__)

#: The 503 of a call whose outcome could not be recorded.
UNWRITABLE = "the dashboard audit log cannot be written, so nothing was done"

Call = Mapping[str, Any]
#: ``describe(call) -> (args, command line)``; an empty command line when there is none.
Describe = Callable[[Call], tuple[dict[str, Any], list[str]]]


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


def mutation_recorder(
    authenticate: Callable[..., Any],
) -> Callable[..., Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]]:
    """The decorator for one app; *authenticate* is its token dependency."""

    def record_call(
        action: str, describe: Describe, *, confirmed: bool = False, keep: tuple[str, ...] = ()
    ) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
        """*confirmed*: a request without ``confirmed: true`` attempts nothing and is not
        recorded. *keep* names answer fields to record, such as a new version number."""

        def wrap(endpoint: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
            @functools.wraps(endpoint)
            async def recorded(*, audit_actor: str, **call: Any) -> Any:
                body = call.get("body")
                if confirmed and not (isinstance(body, Mapping) and body.get("confirmed") is True):
                    return await endpoint(**call)  # the handler refuses it
                args, command = describe(call)

                def record(error: str | None, extra: dict[str, Any] | None = None) -> bool:
                    return write_record(
                        action=action,
                        args=args,
                        cli_equivalent=join_words(command),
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
            recorded.__audit_action__ = action  # type: ignore[attr-defined]
            return recorded

        return wrap

    return record_call
