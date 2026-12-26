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
"""One route for each operation of :mod:`novafabric.serve.console_upload` (experimental).

The body is a JSON object with the parameters; each file is the base64 of its bytes. A
``run_id`` is resolved as every run route resolves one, and a refusal of the resolver is
answered in a fixed sentence.
Nothing else is taken: no multipart, no archive, no ``Content-Encoding``, and no
temporary file is made. The body is read, after authentication, up to the route's cap and
within :data:`MAX_READ_SECONDS`, before anything is held for the audit log or a check.

A refusal is a fixed sentence: it names parameters, never a value of the request, and no
exception text is answered or logged. Each call leaves one record in the dashboard audit
log with the operation, the actor, the run id if one is given, the size and SHA-256 of
each file and the outcome; a
log that cannot be written is answered 503 before anything is checked.

:data:`MAX_UPLOADS_IN_PROGRESS` checks run at a time, apart from the console reads, and
the next is answered 429.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Any, Final

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ValidationError
from starlette.requests import ClientDisconnect

from novafabric.serve.authz import required_scope
from novafabric.serve.body_limits import read_body_capped
from novafabric.serve.console_read import (
    MAX_RESPONSE_BYTES,
    ReadNotFoundError,
    ReadStores,
    ReadTooLargeError,
    ReadUnusableError,
    _run_directory,
)
from novafabric.serve.console_upload import (
    UPLOAD_OPERATIONS,
    BoundRun,
    UploadOperation,
    strict_json,
)
from novafabric.serve.diff_slots import DiffSlots
from novafabric.serve.documented_refusals import documented_refusals
from novafabric.serve.routers.console_read import ConsoleReadResponse

__all__ = ["MAX_READ_SECONDS", "MAX_UPLOADS_IN_PROGRESS", "build_console_upload_router"]

MAX_UPLOADS_IN_PROGRESS: Final = 2
#: How long a request body may take to arrive, in seconds.
MAX_READ_SECONDS: Final = 10.0
_ACTION: Final = "console_upload_check"
#: What is said for each refusal of the run resolver, whose own text can quote the request
#: or name what the run holds.
_RUN_REFUSALS: Final = {
    400: "the run id cannot be used",
    403: "this run holds a link or a special file and is not read",
    404: "this server has no run with this id",
    409: "the run changed while it was read; try again",
}

logger = logging.getLogger(__name__)


def _refusal(status: int, op: UploadOperation, why: str) -> HTTPException:
    return HTTPException(status_code=status, detail=f"{op.id}: {why}")


def _deadline_check(deadline: float) -> Callable[[], None]:
    def check() -> None:
        if time.monotonic() > deadline:
            raise TimeoutError

    return check


def _failed(op: UploadOperation, exc: Exception) -> HTTPException:
    # The type only: the message of an error here can quote the uploaded file.
    ref = uuid.uuid4().hex[:12]
    logger.error(
        "nova serve: the upload check %s failed: %s [error ref %s]",
        op.id,
        type(exc).__name__,
        ref,
    )
    return _refusal(500, op, f"the check failed (details in the server log, error ref {ref})")


def _request_parameters(op: UploadOperation, body: bytes, check: Callable[[], None]) -> BaseModel:
    try:
        envelope = strict_json(body, check=check)
        if not isinstance(envelope, dict):
            raise ValueError
    except ReadTooLargeError as exc:  # its sentence is ours
        raise _refusal(413, op, str(exc)) from None
    except ReadUnusableError as exc:  # its sentence is ours
        raise _refusal(422, op, str(exc)) from None
    except (ValueError, RecursionError):
        raise _refusal(422, op, "the request body is not a usable JSON object") from None
    try:
        return op.params.model_validate(envelope, strict=True)
    except ValidationError as exc:
        # A location can hold a key the caller sent: only a declared name is repeated.
        known = op.params.model_fields
        names = sorted(
            {
                str(error["loc"][0])
                if error["loc"] and error["loc"][0] in known
                else "an unknown parameter"
                for error in exc.errors(include_input=False, include_url=False)
            }
        )
        raise _refusal(422, op, f"the request cannot be used; check {', '.join(names)}") from None


def _file_bytes(op: UploadOperation, name: str, text: str) -> bytes:
    cap = op.files[name]
    too_large = _refusal(413, op, f"{name} is over {cap} bytes; `{op.command}` reads it")
    if len(text) > 4 * ((cap + 2) // 3):
        raise too_large
    try:
        raw = base64.b64decode(text.encode("ascii"), validate=True)
    except ValueError:  # binascii.Error and UnicodeEncodeError are among them
        raise _refusal(422, op, f"{name} is not base64") from None
    if len(raw) > cap:
        raise too_large
    return raw


def _received(
    op: UploadOperation, body: bytes, deadline: float
) -> tuple[BaseModel, dict[str, bytes]]:
    """The parameters and the bytes of the files of *body*. Blocking."""
    check = _deadline_check(deadline)
    try:
        params = _request_parameters(op, body, check)
        files = {name: _file_bytes(op, name, getattr(params, name)) for name in op.files}
    except (HTTPException, TimeoutError):
        raise
    except Exception as exc:
        raise _failed(op, exc) from None
    if op.total_cap is not None and sum(map(len, files.values())) > op.total_cap:
        raise _refusal(413, op, f"the files are together over {op.total_cap} bytes")
    return params, files


def _bound_run(
    op: UploadOperation, params: BaseModel, stores: ReadStores, deadline: float
) -> BoundRun | None:
    """The run *params* names, or ``None`` when it names none."""
    run_id: str | None = getattr(params, "run_id", None)
    if run_id is None:
        return None
    try:
        directory = _run_directory(stores, run_id)
    except ReadNotFoundError:
        raise _refusal(404, op, "this server has no capsule directory") from None
    except HTTPException as exc:
        why = _RUN_REFUSALS.get(exc.status_code, "the run cannot be read")
        raise _refusal(exc.status_code, op, why) from None
    return BoundRun(directory, replace(stores, deadline=deadline))


def _answer(
    op: UploadOperation,
    params: BaseModel,
    files: Mapping[str, bytes],
    deadline: float,
    stores: ReadStores,
) -> bytes:
    """The body of the answer. Blocking."""
    others = params.model_dump_json(exclude=set(op.files))
    if "PRIVATE KEY" in others or any(b"PRIVATE KEY" in raw for raw in files.values()):
        raise _refusal(422, op, "a private key is not taken here")
    check = _deadline_check(deadline)
    try:
        check()
        bound = [_bound_run(op, params, stores, deadline)] if op.stores else []
        found = op.run(files, params, check, *bound)
        body = json.dumps(
            {
                "operation": op.id,
                "result": found.result,
                "truncated": found.truncated,
                "warnings": list(found.warnings),
            },
            allow_nan=False,
        ).encode("ascii")
    except (HTTPException, TimeoutError):
        raise
    except ReadTooLargeError as exc:  # its sentence is ours
        raise _refusal(413, op, str(exc)) from None
    except ReadUnusableError as exc:  # its sentence is ours
        raise _refusal(422, op, str(exc)) from None
    except (ValueError, RecursionError, ArithmeticError):
        why = f"the uploaded file cannot be used; `{op.command}` says why"
        raise _refusal(422, op, why) from None
    except Exception as exc:
        raise _failed(op, exc) from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise _refusal(413, op, f"the result is over {MAX_RESPONSE_BYTES} bytes")
    return body


def _refuse_other_bodies(op: UploadOperation, request: Request) -> None:
    encodings = ", ".join(request.headers.getlist("content-encoding")).strip().lower()
    if encodings not in ("", "identity"):
        raise _refusal(415, op, "send the body without a Content-Encoding")
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind != "application/json":
        raise _refusal(415, op, "send the body as application/json")


def _body_reader(op: UploadOperation) -> Callable[[Request], Awaitable[None]]:
    """A dependency that reads the body before the endpoint is entered.

    The audit recorder around the endpoint holds a descriptor and reserved disk space for
    as long as the call runs, and a sender chooses how long a body takes. A refusal is
    kept for the endpoint to raise, so that it is recorded like any other.
    """

    async def read(request: Request) -> None:
        try:
            _refuse_other_bodies(op, request)
            async with asyncio.timeout(MAX_READ_SECONDS):
                request.state.upload_body = await read_body_capped(request, op.body_cap)
        except TimeoutError:
            why = f"the body did not arrive within {MAX_READ_SECONDS:g} seconds"
            request.state.upload_body = _refusal(408, op, why)
        except HTTPException as exc:
            request.state.upload_body = exc
        except ClientDisconnect:
            # Nobody is left to read the answer; it is here for the audit record.
            request.state.upload_body = _refusal(400, op, "the body was not sent whole")

    return read


def _endpoint(
    op: UploadOperation, slots: DiffSlots, stores: ReadStores
) -> Callable[..., Awaitable[Response]]:
    async def endpoint(request: Request) -> Response:
        # Read before a place is taken: a slow sender holds none.
        body: bytes | HTTPException = request.state.upload_body
        if isinstance(body, HTTPException):
            raise body
        slot = slots.take(MAX_UPLOADS_IN_PROGRESS)
        if slot is None:
            why = f"{MAX_UPLOADS_IN_PROGRESS} upload checks are in progress; try again"
            raise HTTPException(
                status_code=429, detail=f"{op.id}: {why}", headers={"Retry-After": "1"}
            )
        record: dict[str, Any] = request.state.upload_record
        deadline = time.monotonic() + op.timeout_seconds

        async def work() -> bytes:
            params, files = await asyncio.to_thread(_received, op, body, deadline)
            # Here, not in the thread: the record is read from this loop.
            record["files"] = {
                name: {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for name, raw in files.items()
            }
            if (run_id := getattr(params, "run_id", None)) is not None:
                record["run_id"] = run_id
            return await asyncio.to_thread(_answer, op, params, files, deadline, stores)

        try:
            async with asyncio.timeout(op.timeout_seconds):
                answer = await slot.hold(work())
        except TimeoutError:
            why = f"did not finish within {op.timeout_seconds:g} seconds"
            raise _refusal(504, op, why) from None
        return Response(answer, media_type="application/json")

    endpoint.__name__ = f"console_upload_{op.slug.replace('-', '_')}"
    endpoint.__doc__ = (
        f"What `{op.command}` prints for the uploaded file, with JSON output. Stores nothing."
    )
    return endpoint


def _described(description: str) -> dict[str, Any]:
    schema = {"type": "object", "properties": {"detail": {"type": "string"}}}
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def _record_of(op: UploadOperation) -> Callable[[Mapping[str, Any]], tuple[dict[str, Any], str]]:
    def describe(call: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
        # The endpoint adds the files' sizes and digests to this same object.
        record: dict[str, Any] = {"operation": op.id}
        call["request"].state.upload_record = record
        return record, op.command

    return describe


def build_console_upload_router(
    verify_token: Callable[..., Any],
    *,
    record_call: Callable[..., Callable[..., Any]],
    stores: ReadStores,
) -> APIRouter:
    """The router for every upload operation; *record_call* writes its audit records, and
    a run that a request names is looked up in *stores*.

    Raises:
        RuntimeError: an operation's scope is not the one ``ROUTE_SCOPES`` enforces.
    """
    router = APIRouter(tags=["console-read"])
    slots = DiffSlots()
    for op in UPLOAD_OPERATIONS.values():
        if required_scope("POST", op.path) is not op.scope:
            raise RuntimeError(f"ROUTE_SCOPES and upload operation {op.id!r} disagree")
        router.add_api_route(
            op.path,
            record_call(_ACTION, _record_of(op))(_endpoint(op, slots, stores)),
            methods=["POST"],
            operation_id="dashboardConsoleRead"
            + "".join(part.capitalize() for part in op.slug.split("-")),
            # The body is read by the endpoint, so that no refusal repeats any of it.
            openapi_extra={
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": op.params.model_json_schema()}},
                }
            },
            responses={
                200: {"model": ConsoleReadResponse},
                **documented_refusals(401, 403, 413, 422),
                400: _described("The sender left before the body ended."),
                **(
                    {
                        404: _described("This server has no run with this id."),
                        409: _described("The run changed while it was read."),
                    }
                    if op.stores
                    else {}
                ),
                408: _described("The body did not arrive in time."),
                415: _described("The body is not plain `application/json`."),
                429: _described("Too many upload checks are in progress."),
                500: _described("The check failed; the answer holds a reference to the log."),
                503: _described("The dashboard audit log cannot be written."),
                504: _described("The check is over its time limit."),
            },
            response_model=None,
            # In this order: nothing of a body is read for a caller who is not let in.
            dependencies=[Depends(verify_token), Depends(_body_reader(op))],
        )
    return router
