"""The text of a failed object-store call, as the commands may show it."""

from __future__ import annotations

import os


def store_failure_text(exc: BaseException) -> str:
    """*exc* as text, without a password or key that ``NOVA_S3_ENDPOINT_URL`` may hold.

    NovaFabric's own error, such as a chain that fails its integrity check, is kept as
    it is unless it repeats a URL: it says which record is wrong.
    """
    text = str(exc)
    if type(exc).__module__.startswith("novafabric.") and "://" not in text:
        return text
    from novafabric.storage._s3_errors import s3_failure_text  # noqa: PLC0415 — errors only

    return s3_failure_text(exc, os.environ.get("NOVA_S3_ENDPOINT_URL"))
