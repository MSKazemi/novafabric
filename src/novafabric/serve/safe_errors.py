"""Error text that is safe to put in a ``nova serve`` response body.

Many dashboard endpoints answer a failure with ``{"ok": false, "error": ...}``.
When the failure comes from a library or the operating system (``sqlite3``, a
database driver, a ClickHouse or S3 client, ``OSError``, an import of an
optional extra), its text can carry server internals: filesystem paths, SQL,
hostnames, connection strings with credentials, or file contents. That text is
never put in a response. :func:`client_error_text` logs it under a short random
reference and returns a fixed text naming the operation and the reference, so an
operator can find the details in the ``nova serve`` log and a caller sees none
of them.

The returned text is never derived from the exception. A route that returns one
of NovaFabric's own validation or refusal messages catches that exception class
in its own ``except`` clause and builds the response there.

The log line is redacted with the support-bundle ruleset
(:func:`novafabric.support_bundle._redact.redact_line`): a password in a URL's
userinfo or a libpq ``password=``, ``token=``/``ticket=`` query values, bearer
and basic credentials and other known credential shapes are masked in the
message and in every line of the formatted traceback. A PEM private-key block is
masked as one block, over all its lines. Of a text over
:data:`MAX_REDACTED_CHARS` only the first and last whole lines are logged.
"""

from __future__ import annotations

import logging
import secrets
import traceback
from typing import Final

__all__ = ["client_error_text", "redacted_exception_text", "withheld_text"]

logger = logging.getLogger(__name__)

#: The most characters of one error text that are redacted and logged. An error can
#: quote what a request sent, and redaction takes time in proportion to the length.
MAX_REDACTED_CHARS: Final[int] = 32_768


def _reference() -> str:
    return secrets.token_hex(6)


def _redact(text: str) -> str:
    from novafabric.support_bundle._redact import redact_line, redact_private_key_blocks

    # A line of a key body looks like any other base64, so the block is masked before the
    # line rules. Each kept part on its own: one that starts inside a key is read from its
    # start, and one that ends inside a key is masked to its end.
    return "\n".join(
        redact_line(line)
        for part in _cut_at_lines(text)
        for line in redact_private_key_blocks(part).splitlines()
    )


def _cut_at_lines(text: str) -> list[str]:
    """*text*, or the whole lines of its start and end that fit :data:`MAX_REDACTED_CHARS`
    with a note between them of what was left out.

    Redaction goes line by line, so a line is kept whole or left out whole: a part of one
    could hold the start of a secret without what marks it as one.
    """
    if len(text) <= MAX_REDACTED_CHARS:
        return [text]
    half = MAX_REDACTED_CHARS // 2
    start = text.rfind("\n", 0, half) + 1
    end = text.find("\n", len(text) - half) + 1 or len(text)
    return [text[:start], f"[{end - start:,} characters left out]", text[end:]]


def redacted_exception_text(exc: BaseException) -> str:
    """*exc* formatted as a traceback (with its chained causes), every line redacted.

    A long one is cut (:func:`_cut_at_lines`). After a cut, and where a private key is
    named (a block with no end is masked up to the end of the text), it ends with the
    type of *exc*.
    """
    formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    redacted = _redact(formatted.rstrip("\n"))
    # Either may take out the line that names the type.
    if len(formatted) > MAX_REDACTED_CHARS or "PRIVATE KEY" in formatted:
        redacted += f"\nexception type: {type(exc).__qualname__}"
    return redacted


def _refuse_broken_seal(exc: BaseException, *, where: str) -> None:
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        CapsuleSealInvalidError,
    )

    if not isinstance(exc, CapsuleSealInvalidError):
        return
    from fastapi import HTTPException  # noqa: PLC0415 — serve only

    from novafabric.trust.novaseal.removed_seal import CANNOT_TELL_SEALED  # noqa: PLC0415

    if exc.detail == CANNOT_TELL_SEALED:
        problem = "has a damaged capsule.yaml, so it cannot be told whether it was sealed"
    elif exc.reason == "seal_removed":
        problem = "had its .seal removed and no record explains it"
    elif exc.reason == "seal_config_unusable":
        problem = "could not be checked: the NovaSeal configuration here cannot be used"
    else:
        problem = "carries a .seal that does not verify"

    raise HTTPException(
        status_code=409,
        detail=(
            f"{where} refused: capsule {exc.capsule_dir.name} {problem} "
            f"(reason: {exc.reason}). Run `nova verify` on the capsule to "
            "list the problem; its files stay readable in the capsule directory."
        ),
    ) from exc


def client_error_text(
    exc: BaseException, *, where: str, message: str | None = None, run_id: str | None = None
) -> str:
    """Log *exc* under a fresh reference and return text that is safe for a caller.

    The exception's type, message and traceback are logged, redacted: at ERROR for
    a failure, at WARNING for a refusal (*message* given). The returned text is
    *message*, a sentence written by the caller, or else says *where* the failure
    happened; it is prefixed with *run_id* when one is given and ends with the
    reference. It never contains anything taken from *exc*.

    A capsule whose seal does not verify is not a server failure: every export
    refuses it, so a caller that wrote no *message* for it gets a ``409`` raised
    with a fixed text naming the capsule only.
    """
    if message is None:
        _refuse_broken_seal(exc, where=where)
    ref = _reference()
    level, outcome = (
        (logging.ERROR, "failed") if message is None else (logging.WARNING, "refused")
    )
    logger.log(
        level,
        "nova serve: %s %s [error ref %s]\n%s",
        where,
        outcome,
        ref,
        redacted_exception_text(exc),
    )
    if message is None:
        cause = (
            ": an optional dependency could not be imported"
            if isinstance(exc, ImportError)
            else ""
        )
        message = f"{where} failed{cause}"
    # A directory name that is not UTF-8 cannot go into a JSON response as it is.
    name = run_id.encode("utf-8", "backslashreplace").decode("utf-8") if run_id else ""
    subject = f"capsule {name}: " if name else ""
    return f"{subject}{message} (details in the server log, error ref {ref})"


def withheld_text(detail: str, *, where: str, message: str | None = None) -> str:
    """Log *detail*, an error text built elsewhere, and return a safe replacement.

    For a failure reported as a string by code that already caught the
    exception (no traceback is left to log). *detail* is redacted in the log.
    *message* is the caller's own sentence for a refusal, as in
    :func:`client_error_text`.
    """
    ref = _reference()
    level, outcome = (
        (logging.ERROR, "failed") if message is None else (logging.WARNING, "refused")
    )
    logger.log(
        level, "nova serve: %s %s [error ref %s]: %s", where, outcome, ref, _redact(detail)
    )
    return f"{message or f'{where} failed'} (details in the server log, error ref {ref})"
