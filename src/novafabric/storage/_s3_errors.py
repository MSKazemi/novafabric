"""The text of a failed call to an AWS service, as it may be shown."""

from __future__ import annotations

import os
import re

from novafabric.proxy._url import redacted_url

#: How botocore starts an error about the endpoint URL itself; the whole URL follows.
_QUOTES_ENDPOINT = re.compile(r"\b(?:custom|invalid) endpoint\b", re.IGNORECASE)


def s3_failure_text(exc: BaseException, endpoint: str | None = None) -> str:
    """:func:`aws_failure_text` of an S3 call."""
    return aws_failure_text(exc, "S3", endpoint)


def aws_failure_text(exc: BaseException, service: str, endpoint: str | None = None) -> str:
    """*exc* as text, without a password or key the endpoint URL may hold.

    botocore's own errors quote the endpoint, whole or in part, so when the URL has
    user info, a query or a fragment, or is malformed, their text is left out. An answer
    of the store (``ClientError``) does not quote it and is kept. *endpoint* is the URL
    that was configured; without one, the variables botocore itself reads are used. An
    endpoint from the AWS config file is not known here, so a text that says the endpoint
    is not valid is always left out.
    """
    names = (f"AWS_ENDPOINT_URL_{service}", "AWS_ENDPOINT_URL")
    text = str(exc)
    if isinstance(getattr(exc, "response", None), dict):
        return text
    endpoint = endpoint or next((v for n in names if (v := os.environ.get(n))), "")
    plain = not endpoint or redacted_url(endpoint) == endpoint
    if plain and "@" not in text and not _QUOTES_ENDPOINT.search(text):
        return text
    where = f" at {redacted_url(endpoint)}" if endpoint else ""
    return (
        f"{type(exc).__name__}{where} (details not shown: they can quote the endpoint "
        "URL, which may hold a password)"
    )
