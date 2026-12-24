"""The text of a failed S3 call, as it may be shown."""

from __future__ import annotations

import os

from novafabric.proxy._url import redacted_url

_ENDPOINT_ENV = ("AWS_ENDPOINT_URL_S3", "AWS_ENDPOINT_URL")


def s3_failure_text(exc: BaseException, endpoint: str | None = None) -> str:
    """*exc* as text, without a password or key the endpoint URL may hold.

    botocore's own errors quote the endpoint, whole or in part, so when the URL has
    user info, a query or a fragment their text is left out. An answer of the store
    (``ClientError``) does not quote it and is kept. *endpoint* is the URL that was
    configured; without one, the variables botocore itself reads are used.
    """
    text = str(exc)
    if isinstance(getattr(exc, "response", None), dict):
        return text
    endpoint = endpoint or next((v for n in _ENDPOINT_ENV if (v := os.environ.get(n))), "")
    if "@" not in text and not any(mark in endpoint for mark in "@?#"):
        return text
    where = f" at {redacted_url(endpoint)}" if endpoint else ""
    return (
        f"{type(exc).__name__}{where} (details not shown: they can quote the endpoint "
        "URL, which may hold a password)"
    )
