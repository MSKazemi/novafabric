"""What a failed object-store call says, and the text of it as the commands may show it."""

from __future__ import annotations

import os
import sqlite3

from pydantic import ValidationError

from novafabric.object_capsule_store.exceptions import (
    CASMismatchError,
    ChainCommitConflict,
    WormPolicyViolation,
)

#: The errors of the storage clients for a call that got no answer, by name: the clients are
#: optional. An answer that refuses one object, as "access denied", is none of them.
_NO_ANSWER = frozenset(
    {
        "botocore.exceptions.BotoCoreError",
        "azure.core.exceptions.ServiceRequestError",
        "azure.core.exceptions.ServiceResponseError",
        "azure.core.exceptions.ClientAuthenticationError",
        "google.auth.exceptions.GoogleAuthError",
        "google.api_core.exceptions.RetryError",
        "google.api_core.exceptions.Unauthorized",
    }
)

#: Those of them, and of ``OSError``, for one object that the store did send: its checksum is
#: wrong, or its body is cut short. The next object can be good.
_DAMAGED = frozenset(
    {
        "botocore.exceptions.FlexibleChecksumError",
        "botocore.exceptions.IncompleteReadError",
        "botocore.exceptions.ResponseStreamingError",
        "requests.exceptions.ChunkedEncodingError",
        "requests.exceptions.ContentDecodingError",
    }
)

#: The S3 answers that refuse the login itself, so every later call as well.
_LOGIN_REFUSED = frozenset(
    {
        "ExpiredToken",
        "InvalidAccessKeyId",
        "InvalidToken",
        "RequestTimeTooSkewed",
        "SignatureDoesNotMatch",
        "TokenRefreshRequired",
    }
)


#: One read without an answer can be chance, such as a connection that was closed. This many
#: runs in a row are a store that is gone.
NO_ANSWERS_TO_STOP = 2


def store_gave_no_answer(exc: BaseException) -> bool:
    """Whether the store did not answer, or refused the login.

    See :data:`NO_ANSWERS_TO_STOP` for what follows. An answer about one object, such as
    "access denied" or a damaged body, is none.
    """
    names = {f"{cls.__module__}.{cls.__name__}" for cls in type(exc).__mro__}
    if names & _DAMAGED:
        return False
    return (
        isinstance(exc, OSError)
        or bool(names & _NO_ANSWER)
        or _s3_answer(exc, "Error", "Code") in _LOGIN_REFUSED
    )


def store_is_failing(exc: BaseException) -> bool:
    """:func:`store_gave_no_answer`, or the store answered with an error of its own (5xx).

    For a check, which may stop early and say so. A rebuild goes on after a 5xx: a store can
    give one for a single damaged object, and each run that is left out is lost data.
    """
    status = (
        _s3_answer(exc, "ResponseMetadata", "HTTPStatusCode")
        or getattr(exc, "status_code", None)  # azure
        or getattr(exc, "code", None)  # google
    )
    return store_gave_no_answer(exc) or (isinstance(status, int) and status >= 500)


#: The base errors of the storage clients, by name: the clients are optional.
_CLIENT_ERRORS = frozenset(
    {
        "azure.core.exceptions.AzureError",
        "boto3.exceptions.Boto3Error",
        "botocore.exceptions.BotoCoreError",
        "botocore.exceptions.ClientError",
        "google.api_core.exceptions.GoogleAPIError",
        "google.auth.exceptions.GoogleAuthError",
        "http.client.HTTPException",
        "urllib3.exceptions.HTTPError",
    }
)

#: Errors that are about a write or a shared resource, never about one row's data.
_NOT_THE_ROW = (
    OSError,  # includes ConnectionError and TimeoutError
    sqlite3.Error,
    CASMismatchError,  # an upload changed on the way
    ChainCommitConflict,  # documented as transient
    WormPolicyViolation,  # the bucket's lock setup, or a lock that could not be read back
)


def _object_is_missing_or_damaged(exc: BaseException) -> bool:
    """Whether *exc* says that this one object is gone or does not hold its bytes."""
    if isinstance(exc, FileNotFoundError):
        # With an errno it is a local file, such as a key file or a login token file.
        # The adapter that keeps objects in memory raises it without one.
        return exc.errno is None
    names = {f"{cls.__module__}.{cls.__name__}" for cls in type(exc).__mro__}
    return (
        "botocore.exceptions.FlexibleChecksumError" in names
        # InvalidCiphertextException: AWS KMS says the wrapped data key is damaged.
        or _s3_answer(exc, "Error", "Code") in ("NoSuchKey", "InvalidCiphertextException")
        or getattr(exc, "error_code", None) == "BlobNotFound"  # azure
        or ("google.api_core.exceptions.NotFound" in names and "No such object" in str(exc))
    )


def failure_is_not_the_rows(exc: BaseException) -> bool:
    """Whether a failed WAL drain says nothing against the row that was being drained.

    ``True`` for a store, network or local-database error: the row can succeed once that is
    repaired, so it must not count towards dead-lettering. ``False`` for a missing or damaged
    object, and for every error that is not one of those above.

    The causes of *exc* are read too, because the chain writer and the envelope decryption
    wrap the store's error in their own. A suppressed context (``raise ... from None``)
    is read as well: it still holds what failed.
    """
    seen: set[int] = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        if _object_is_missing_or_damaged(link):
            return False
        names = {f"{cls.__module__}.{cls.__name__}" for cls in type(link).__mro__}
        if isinstance(link, _NOT_THE_ROW) or names & _CLIENT_ERRORS:
            return True
        link = link.__cause__ or link.__context__
    return False


def _s3_answer(exc: BaseException, part: str, key: str) -> object:
    """One value of the answer that a botocore ``ClientError`` holds, or ``None``."""
    response = getattr(exc, "response", None)
    values = response.get(part) if isinstance(response, dict) else None
    return values.get(key) if isinstance(values, dict) else None


def store_failure_text(exc: BaseException) -> str:
    """*exc* as text, without a password or key that ``NOVA_S3_ENDPOINT_URL`` may hold.

    NovaFabric's own error, such as a chain that fails its integrity check, is kept as
    it is unless it repeats a URL: it says which record is wrong. The error of a record
    that does not parse quotes the record, so only its type is named.
    """
    if isinstance(exc, ValidationError):
        return f"the record cannot be read ({type(exc).__name__})"
    text = str(exc)
    if type(exc).__module__.startswith("novafabric.") and "://" not in text:
        return text
    from novafabric.storage._s3_errors import s3_failure_text  # noqa: PLC0415 — errors only

    return s3_failure_text(exc, os.environ.get("NOVA_S3_ENDPOINT_URL"))
