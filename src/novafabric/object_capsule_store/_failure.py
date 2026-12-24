"""The text of a failed object-store call, as the commands may show it."""

from __future__ import annotations

import os

from pydantic import ValidationError

#: The errors of the storage clients for a call that got no answer, by name: the clients are
#: optional. An answer that refuses one object, as "access denied", is none of them.
_NO_ANSWER = frozenset(
    {
        "botocore.exceptions.BotoCoreError",
        "azure.core.exceptions.ServiceRequestError",
        "azure.core.exceptions.ServiceResponseError",
        "google.auth.exceptions.GoogleAuthError",
        "google.api_core.exceptions.RetryError",
    }
)


#: One read without an answer can be one damaged object, such as a wrong checksum or a body
#: that is cut short. This many runs in a row are a store that is gone.
NO_ANSWERS_TO_STOP = 2


def store_gave_no_answer(exc: BaseException) -> bool:
    """Whether a read got no usable answer. See :data:`NO_ANSWERS_TO_STOP` for what follows."""
    return isinstance(exc, OSError) or any(
        f"{cls.__module__}.{cls.__name__}" in _NO_ANSWER for cls in type(exc).__mro__
    )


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
