"""Error types and HTTP error envelope for the NovaFabric REST API.

All error responses follow the ADR-0017 envelope:
    {"error": {"code": "<string>", "message": "<string>", "details": {...}}}
"""

from __future__ import annotations

import errno
import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from novafabric._bounded_yaml import YamlLimitError
from novafabric._storage_full import is_full_volume
from novafabric._stored_record import StoredRecordError
from novafabric.capsule._manifest_write import SEALED_DIRECTORY_REFUSAL, SealedCapsuleError

if TYPE_CHECKING:  # capsule_store imports this module
    from novafabric.server.capsule_store import CapsuleUnreadableError

_log = logging.getLogger(__name__)


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    """Build a standard error envelope JSON response."""
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
            }
        },
    )


# ---------- named exception classes ----------


class NotFoundError(Exception):
    """Resource not found."""

    def __init__(self, message: str, code: str = "not_found") -> None:
        super().__init__(message)
        self.code = code


class ConflictError(Exception):
    """Resource conflict (duplicate, invalid lifecycle transition)."""

    def __init__(
        self,
        message: str,
        code: str = "conflict",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class ValidationError(Exception):
    """Spec or request body validation failure."""

    def __init__(
        self,
        message: str,
        code: str = "validation_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class PayloadTooLargeError(Exception):
    """Upload exceeds ``server.ingest.max_upload_bytes`` (ADR-0203, 413)."""

    def __init__(
        self,
        message: str,
        code: str = "payload_too_large",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class StorageWriteError(Exception):
    """The server's own storage did not take the data: it is full, or read-only.

    507 when it is full, 503 when it forbids writing. Never the client's fault, and
    nothing of the request was stored.
    """

    def __init__(self, *, full: bool, deleting: bool = False) -> None:
        if deleting:
            text = (
                "The server's storage is full, and a delete first needs a little space "
                "itself. Nothing was deleted; free some space on the server and retry."
                if full
                else "The server's storage cannot be written. Nothing was deleted; retry later."
            )
        else:
            text = (
                "The server's storage is full. Nothing was stored; retry when there is "
                "space again."
                if full
                else "The server's storage cannot be written. Nothing was stored; retry later."
            )
        super().__init__(text)
        self.status_code = 507 if full else 503
        self.code = "storage_full" if full else "storage_not_writable"

    @classmethod
    def of(
        cls, exc: BaseException | None, *, deleting: bool = False
    ) -> StorageWriteError | None:
        """The refusal for *exc*, or ``None`` when it is not a full or read-only store."""
        number = exc.errno if isinstance(exc, OSError) else None
        # The low byte is the primary code, the rest says more about it.
        database = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if is_full_volume(exc):
            return cls(full=True, deleting=deleting)
        if (
            number in (errno.EROFS, errno.EACCES, errno.EPERM)
            or database == sqlite3.SQLITE_READONLY
        ):
            return cls(full=False, deleting=deleting)
        return None

    @classmethod
    def of_delete(cls, exc: Exception) -> StorageWriteError | None:
        """The refusal for a ``DeleteFailedError`` that left the capsule as it was."""
        if getattr(exc, "code", None) != "delete_failed":
            return None  # the rollback failed too: that needs an operator, not a retry
        from novafabric.retention.holds import HoldLockError  # noqa: PLC0415
        from novafabric.serve.refusal_text import hold_lock_refusal  # noqa: PLC0415

        cause = exc.__cause__
        if isinstance(cause, HoldLockError):  # says which lock file, and what to change
            refused = cls.of(cause, deleting=True) or cls(full=False, deleting=True)
            refused.args = (f"Nothing was deleted. {hold_lock_refusal(cause)}",)
            return refused
        return cls.of(cause, deleting=True)


class PreconditionFailedError(Exception):
    """Promotion gate blocked (agent missing passing eval)."""

    def __init__(self, message: str, code: str = "precondition_failed") -> None:
        super().__init__(message)
        self.code = code


class ForbiddenError(Exception):
    """An authenticated caller may not perform this action (403).

    Raised by a policy gate rather than by RBAC, e.g. a single-actor promotion
    into a protected stage without an explicit ``promote_direct`` allow (ADR-0312).
    """

    def __init__(self, message: str, code: str = "forbidden") -> None:
        super().__init__(message)
        self.code = code


class BadRequestError(Exception):
    """Invalid request parameters."""

    def __init__(self, message: str, code: str = "bad_request") -> None:
        super().__init__(message)
        self.code = code


class UnsupportedWithObjectStoreError(Exception):
    """The operation needs capsules in the server's capsule directory (501)."""

    code = "unsupported_with_object_store"


# ---------- FastAPI exception handlers ----------


async def unsupported_with_object_store_handler(
    request: Request, exc: UnsupportedWithObjectStoreError
) -> JSONResponse:
    return error_response(501, exc.code, str(exc))


#: A fixed text: the cause can name hosts and buckets, and is logged where it is raised.
STORE_UNAVAILABLE = "The capsule store did not answer or did not confirm the operation; retry."


async def capsule_store_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    answer = error_response(503, "capsule_store_unavailable", STORE_UNAVAILABLE)
    answer.headers["Retry-After"] = "5"
    return answer


async def http_error_handler(request: Request, exc: HTTPException) -> Response:
    """FastAPI's own answer, except when the server had no room for the request body.

    A large upload is first kept in the temporary directory. When that is full, the
    framework reports the body as unparseable: a 400 that blames the client.
    """
    refused = StorageWriteError.of(exc.__cause__) if exc.status_code == 400 else None
    if refused is None:
        return await http_exception_handler(request, exc)
    _log.warning("request body refused, it cannot be kept: %s", exc.__cause__)
    return await storage_write_handler(request, refused)


async def storage_write_handler(request: Request, exc: StorageWriteError) -> JSONResponse:
    # The path is in the log line written where this is raised, not in the answer.
    answer = error_response(exc.status_code, exc.code, str(exc))
    # The Python client retries a 503 after this long, and never a 507.
    answer.headers["Retry-After"] = "60" if exc.status_code == 507 else "5"
    return answer


async def capsule_store_busy_handler(request: Request, exc: Exception) -> JSONResponse:
    answer = error_response(503, "server_busy", "The server is busy; retry.")
    answer.headers["Retry-After"] = "5"
    return answer


def capsule_unreadable_text(exc: CapsuleUnreadableError) -> str:
    """The same text as for a ``capsule.yaml`` that is there and cannot be read."""
    from novafabric.serve.safe_errors import client_error_text  # noqa: PLC0415

    message = f"capsule.yaml of {exc.run_id} is present but cannot be used"
    return client_error_text(exc, where="reading capsule.yaml", message=message)


async def capsule_unreadable_handler(
    request: Request, exc: CapsuleUnreadableError
) -> JSONResponse:
    return error_response(409, "capsule_file_unusable", capsule_unreadable_text(exc))


async def capsule_integrity_handler(request: Request, exc: Exception) -> JSONResponse:
    return error_response(
        500,
        "capsule_integrity_failed",
        "The stored capsule failed its integrity check and is not served.",
    )


async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
    return error_response(404, exc.code, str(exc))


async def conflict_handler(request: Request, exc: ConflictError) -> JSONResponse:
    return error_response(409, exc.code, str(exc), exc.details)


async def validation_error_handler(request: Request, exc: ValidationError) -> JSONResponse:
    return error_response(422, exc.code, str(exc), exc.details)


async def payload_too_large_handler(
    request: Request, exc: PayloadTooLargeError
) -> JSONResponse:
    # No Retry-After header — size does not decay on a clock (spec).
    return error_response(413, exc.code, str(exc), exc.details)


async def precondition_failed_handler(
    request: Request, exc: PreconditionFailedError
) -> JSONResponse:
    return error_response(412, exc.code, str(exc))


async def bad_request_handler(request: Request, exc: BadRequestError) -> JSONResponse:
    return error_response(400, exc.code, str(exc))


async def forbidden_error_handler(request: Request, exc: ForbiddenError) -> JSONResponse:
    return error_response(403, exc.code, str(exc))


async def yaml_limit_handler(request: Request, exc: YamlLimitError) -> JSONResponse:
    return error_response(422, "yaml_document_refused", str(exc))


async def stored_record_handler(request: Request, exc: StoredRecordError) -> JSONResponse:
    """422 with a fixed text. The parser's error, and which record it is, are logged only."""
    from novafabric.serve.safe_errors import client_error_text  # noqa: PLC0415

    message = client_error_text(exc, where="reading a stored record", message=str(exc))
    if request.url.path.startswith("/scim/"):
        from novafabric.server.routes.scim import scim_refusal  # noqa: PLC0415

        return scim_refusal(422, message)
    return error_response(422, "validation_error", message)


async def sealed_capsule_handler(request: Request, exc: SealedCapsuleError) -> JSONResponse:
    # The message names server paths: logged, never returned.
    _log.warning("refused: %s", exc)
    return error_response(409, "sealed_capsule", SEALED_DIRECTORY_REFUSAL)


def register_handlers(app: Any) -> None:
    """Attach all custom exception handlers to a FastAPI app instance."""
    app.add_exception_handler(NotFoundError, not_found_handler)
    app.add_exception_handler(ConflictError, conflict_handler)
    app.add_exception_handler(ValidationError, validation_error_handler)
    app.add_exception_handler(PayloadTooLargeError, payload_too_large_handler)
    app.add_exception_handler(StorageWriteError, storage_write_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(PreconditionFailedError, precondition_failed_handler)
    app.add_exception_handler(BadRequestError, bad_request_handler)
    app.add_exception_handler(ForbiddenError, forbidden_error_handler)
    app.add_exception_handler(StoredRecordError, stored_record_handler)
    app.add_exception_handler(YamlLimitError, yaml_limit_handler)
    app.add_exception_handler(SealedCapsuleError, sealed_capsule_handler)
