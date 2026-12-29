# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""One route for each operation of :mod:`novafabric.serve.console_read` (experimental).

``nova serve --console-read`` mounts ``POST /api/console/read/<slug>`` for each entry of
the registry, and nothing without the flag. The paths are literal: there is no route that
takes an operation's name from the request.

A request body is read up to :data:`MAX_BODY_BYTES`. :data:`MAX_IN_PROGRESS` operations run
at a time and the next is answered 429. One that is over its time is answered 504, and
keeps its place until its thread has ended, since a thread cannot be stopped.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any, Final

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from fastapi.routing import APIRoute
from pydantic import BaseModel

from novafabric._oneline import VERDICT_CHARS
from novafabric._sqlite_snapshot import SnapshotTooLargeError
from novafabric.serve.authz import required_scope
from novafabric.serve.body_limits import read_body_capped
from novafabric.serve.console_read import (
    MAX_RESPONSE_BYTES,
    OPERATIONS,
    KeyStoreBusyError,
    ReadLimitError,
    ReadNotFoundError,
    ReadOperation,
    ReadStores,
    ReadTooLargeError,
    ReadUnavailableError,
    ReadUnusableError,
    RedactionLimitError,
    StreamsLimitError,
    _StoredErrorKind,
)
from novafabric.serve.diff_slots import DiffSlots
from novafabric.serve.documented_refusals import documented_refusals
from novafabric.serve.safe_errors import client_error_text
from novafabric.serve.shown_paths import full_paths, shown_path, shown_record

__all__ = ["MAX_BODY_BYTES", "MAX_IN_PROGRESS", "ConsoleReadResponse", "build_console_read_router"]

MAX_BODY_BYTES: Final = 64 * 1024
MAX_IN_PROGRESS: Final = 4

_PATHS_SHORTENED: Final = "server paths in this result are shortened for this credential"
_TEXT_WITHHELD: Final = "some text of this record is withheld or shortened for this credential"
_TEXT_CUT: Final = f"some long text in this result is cut after {VERDICT_CHARS} characters"


class ConsoleReadResponse(BaseModel):
    operation: str
    #: What the operation's command prints with ``--json``.
    result: dict[str, Any] | list[dict[str, Any]]
    #: Whether a list in ``result`` was cut at the row or size limit.
    truncated: bool
    warnings: list[str]


class _CappedRequest(Request):
    async def body(self) -> bytes:
        if not hasattr(self, "_body"):
            self._body = await read_body_capped(self, MAX_BODY_BYTES)
        return self._body


class _CappedRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:  # type: ignore[override]
        handler = super().get_route_handler()

        async def capped(request: Request) -> Response:
            return await handler(_CappedRequest(request.scope, request.receive))

        return capped


def _shortened(value: Any, fields: dict[str, Callable[[str], str]]) -> Any:
    """*value* with the text of each of *fields*, at any depth, as its function gives it."""
    if isinstance(value, list):
        return [_shortened(item, fields) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: fields[key](item)
        if key in fields and isinstance(item, str)
        else _shortened(item, fields)
        for key, item in value.items()
    }


def _shown(op: ReadOperation, result: Any, *, full: bool) -> Any:
    """*result* with its server paths as *full* allows."""
    fields: dict[str, Callable[[str], str]] = {
        **dict.fromkeys(op.path_fields, _shown_reference),
        **dict.fromkeys(op.name_fields, _shown_name),
    }
    return result if full or not fields else _shortened(result, fields)


def _shown_name(text: str) -> str:
    """The last component of a location, with the digest after it."""
    return re.split(r"[/\\]", text)[-1]


def _shown_reference(text: str) -> str:
    # A path alone may hold spaces; one inside a reference is found as in any text.
    if os.path.isabs(text):
        return shown_path(text, full=False)
    shown: str = shown_record(text, full=False)
    return shown


def _answer(op: ReadOperation, stores: ReadStores, params: BaseModel, full: bool) -> bytes:
    """The body for *params*. Blocking. Its errors are the answers of a refusal."""
    where = f"the read operation {op.id}"
    try:
        found = op.run(stores, params, op.max_rows)
        record = found.result
        if not full and op.for_reader is not None:
            record = op.for_reader(stores, record)
        withheld = record != found.result
        cut = False
        if op.shorten is not None:
            record, cut = op.shorten(record)  # after the cleaning, never before it
        shown = _shown(op, record, full=full)
        warnings = list(found.warnings)
        if withheld:
            warnings.append(_TEXT_WITHHELD)
        if cut:
            warnings.append(_TEXT_CUT)
        if shown != record:
            warnings.append(_PATHS_SHORTENED)
        body = json.dumps(
            {
                "operation": op.id,
                "result": shown,
                "truncated": found.truncated,
                "warnings": warnings,
            },
            allow_nan=False,
        ).encode("ascii")
    except TimeoutError:
        raise  # a copy stopped at the deadline: 504, from the endpoint
    except HTTPException:
        raise  # the run resolver's own 400, 403, 404 or 409
    except ReadLimitError as exc:
        raise _too_large(op, "capsule.yaml of this run is over this server's read limit") from exc
    except StreamsLimitError as exc:
        raise _too_large(op, "the evidence streams of this run are over the read limit") from exc
    except RedactionLimitError as exc:
        why = "redaction_manifest.json of this run is over the read limit"
        raise _too_large(op, why) from exc
    except ReadTooLargeError as exc:
        raise _too_large(op, str(exc)) from exc
    except SnapshotTooLargeError as exc:
        text = client_error_text(
            exc,
            where=where,
            message=f"{op.id}: a database is being written to and is too large to copy; "
            f"try again, or use `{op.command}`",
        )
        raise HTTPException(status_code=503, detail=text) from exc
    except KeyStoreBusyError as exc:
        text = client_error_text(
            exc,
            where=where,
            message=f"{op.id}: the key store is being written to, or a write to it was "
            f"cut off; try again, or use `{op.command}`",
        )
        raise HTTPException(status_code=503, detail=text) from exc
    except ReadUnavailableError as exc:
        text = client_error_text(exc, where=where, message=f"{op.id}: {exc}")
        raise HTTPException(status_code=503, detail=text) from exc
    except ReadNotFoundError as exc:
        text = client_error_text(exc, where=where, message=f"{op.id}: {exc}")
        raise HTTPException(status_code=404, detail=text) from exc
    except ReadUnusableError as exc:
        text = client_error_text(
            exc, where=where, message=f"{op.id}: {exc}; `{op.command}` says more"
        )
        raise HTTPException(status_code=422, detail=text) from exc
    except _unusable_record() as exc:
        text = client_error_text(
            _without_stored_text(exc),
            where=where,
            message=f"{op.id}: a stored record cannot be used; `{op.command}` says which",
        )
        raise HTTPException(status_code=422, detail=text) from exc
    except Exception as exc:
        reason = getattr(exc, "sqlite_errorname", "")
        # A damaged database has one answer for the whole server (create_app).
        if reason.startswith(("SQLITE_NOTADB", "SQLITE_CORRUPT")):
            raise
        if reason.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
            text = client_error_text(
                exc, where=where, message=f"{op.id}: a database stayed locked; try again"
            )
            raise HTTPException(status_code=504, detail=text) from exc
        raise HTTPException(status_code=500, detail=client_error_text(exc, where=where)) from exc
    if len(body) > MAX_RESPONSE_BYTES:
        raise _too_large(op)
    return body


def _too_large(op: ReadOperation, why: str = "") -> HTTPException:
    why = why or f"the result is over {MAX_RESPONSE_BYTES} bytes"
    return HTTPException(status_code=413, detail=f"{op.id}: {why}; `{op.command}` prints it")


def _unusable_record() -> tuple[type[Exception], ...]:
    from novafabric.registry.prompts import PromptIntegrityError  # noqa: PLC0415

    # ValueError: bad JSON, a record that is not valid, NaN. RecursionError: nesting.
    return (ValueError, RecursionError, PromptIntegrityError)


def _without_stored_text(exc: BaseException) -> Exception:
    """*exc* for the server log: its class and where it was raised, not what it says.

    The text of a record that does not validate, and of its causes, quotes the record.
    """
    safe = _StoredErrorKind(type(exc).__name__)
    cause = exc.__cause__
    if isinstance(cause, _StoredErrorKind):  # already reduced to what may be said
        cause.__cause__, cause.__suppress_context__ = None, True  # nothing behind it
        safe.__cause__ = cause
    return safe.with_traceback(exc.__traceback__)


def _busy(detail: str) -> HTTPException:
    return HTTPException(status_code=429, detail=detail, headers={"Retry-After": "1"})


def _endpoint(
    op: ReadOperation, stores: ReadStores, slots: DiffSlots
) -> Callable[..., Awaitable[Response]]:
    own = DiffSlots()  # the one place of an operation that runs alone

    async def endpoint(request: Request, params: BaseModel) -> Response:
        only = own.take(1) if op.alone else None
        if op.alone and only is None:
            raise _busy("a report of this kind is being built; try again")
        slot = slots.take(MAX_IN_PROGRESS)
        if slot is None:
            if only is not None:
                only.release()
            raise _busy(f"{MAX_IN_PROGRESS} console reads are in progress; try again")
        timed = replace(stores, deadline=time.monotonic() + op.timeout_seconds)
        work = asyncio.to_thread(_answer, op, timed, params, full_paths(request))
        if only is not None:
            work = only.hold(work)
        try:
            async with asyncio.timeout(op.timeout_seconds):
                body = await slot.hold(work)
        except TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=f"{op.id} did not finish within {op.timeout_seconds:g} seconds",
            ) from exc
        return Response(body, media_type="application/json")

    # FastAPI reads the body model from the signature.
    kind = inspect.Parameter.POSITIONAL_OR_KEYWORD
    endpoint.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [
            inspect.Parameter("request", kind, annotation=Request),
            inspect.Parameter("params", kind, annotation=op.params),
        ]
    )
    endpoint.__name__ = f"console_read_{op.slug.replace('-', '_')}"
    endpoint.__doc__ = f"What `{op.command}` prints with JSON output. Changes nothing."
    return endpoint


def _described(description: str) -> dict[str, Any]:
    schema = {"type": "object", "properties": {"detail": {"type": "string"}}}
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def build_console_read_router(
    verify_token: Callable[..., Any],
    *,
    stores: ReadStores,
) -> APIRouter:
    """The router for every operation of the registry, on *stores*.

    Raises:
        RuntimeError: an operation's scope is not the one ``ROUTE_SCOPES`` enforces.
    """
    router = APIRouter(tags=["console-read"], route_class=_CappedRoute)
    slots = DiffSlots()
    for op in OPERATIONS.values():
        if required_scope("POST", op.path) is not op.scope:
            raise RuntimeError(f"ROUTE_SCOPES and read operation {op.id!r} disagree on its scope")
        router.add_api_route(
            op.path,
            _endpoint(op, stores, slots),
            methods=["POST"],
            operation_id="dashboardConsoleRead"
            + "".join(part.capitalize() for part in op.slug.split("-")),
            responses={
                200: {"model": ConsoleReadResponse},
                **documented_refusals(401, 403, 413, 422),
                **(documented_refusals(400, 409) if "capsule_dir" in op.stores else {}),
                404: _described("What the parameters name does not exist."),
                429: _described(
                    "Too many console reads are in progress"
                    + (", or this one already is." if op.alone else ".")
                ),
                503: _described("A database is damaged, or in use and too large to copy."),
                504: _described("The operation is over its time limit, or a database is locked."),
            },
            response_model=None,
            dependencies=[Depends(verify_token)],
        )
    return router
