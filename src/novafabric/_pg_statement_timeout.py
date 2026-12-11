"""A bounded ``statement_timeout`` for Postgres queries that take user input.

A lineage traversal or a filtered run listing can hold a primary Postgres
connection, and the locks its statements take, for as long as the server lets it. Nothing in the
tree set a timeout, so the bound was whatever the operator had configured on
the role or the database, and by default that is none.

This module gives every such query a transaction-scoped bound:

* :func:`resolve_statement_timeout_ms` reads ``NOVAFABRIC_PG_STATEMENT_TIMEOUT_MS``
  (milliseconds, default :data:`DEFAULT_STATEMENT_TIMEOUT_MS` = 30 s). ``0``
  turns the bound off; an unparseable or negative value falls back to the
  default and logs a warning, so a typo never removes the bound.
* :func:`apply_local_statement_timeout` issues ``SET LOCAL statement_timeout``
  inside the caller's open transaction. It is transaction-scoped on purpose: a
  session-scoped ``SET`` or a libpq ``options=-c …`` startup parameter would
  outlive the request on a pooled connection, and PgBouncer in transaction
  mode rejects startup options outright. It never **loosens** a tighter value
  the operator set on the role or database: it reads the session's current
  value from ``pg_settings`` first and leaves a smaller non-zero one alone.
* :func:`is_statement_timeout` recognises the cancellation (SQLSTATE ``57014``,
  psycopg's ``QueryCanceled``) without importing psycopg, so each caller can
  re-raise it as its own named error instead of a raw driver error.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

__all__ = [
    "DEFAULT_STATEMENT_TIMEOUT_MS",
    "ENV_VAR",
    "QUERY_CANCELED_SQLSTATE",
    "StatementTimeoutError",
    "apply_local_statement_timeout",
    "is_statement_timeout",
    "resolve_statement_timeout_ms",
]

_log = logging.getLogger(__name__)

#: Environment variable that sets the bound, in milliseconds. ``0`` disables it.
ENV_VAR = "NOVAFABRIC_PG_STATEMENT_TIMEOUT_MS"

#: The default bound: 30 s. Generous for an interactive query, short enough
#: that one runaway traversal cannot pin a connection for minutes.
DEFAULT_STATEMENT_TIMEOUT_MS = 30_000

#: SQLSTATE of ``query_canceled`` — raised for a statement timeout (and for an
#: explicit ``pg_cancel_backend``, which the messages below also cover).
QUERY_CANCELED_SQLSTATE = "57014"

#: The session's current value in its base unit (milliseconds), as an integer.
#: ``SHOW`` would return a unit-suffixed string (``5s``, ``1min``) to parse.
_CURRENT_SQL = "SELECT setting FROM pg_settings WHERE name = 'statement_timeout'"


class StatementTimeoutError(RuntimeError):
    """A Postgres query ran past its ``statement_timeout`` and was cancelled.

    Each backend raises its own subclass. The message names the bound and the
    setting that controls it; it never carries the SQL or the driver's error.
    """

    def __init__(self, what: str, timeout_ms: int) -> None:
        self.timeout_ms = timeout_ms
        bound = (
            f"NovaFabric's bound is {timeout_ms} ms ({ENV_VAR})"
            if timeout_ms > 0
            else f"NovaFabric's bound is off ({ENV_VAR}=0)"
        )
        super().__init__(
            f"{what} was cancelled by Postgres (SQLSTATE {QUERY_CANCELED_SQLSTATE}): it ran "
            f"past a statement timeout or an operator cancelled it. {bound}; a tighter "
            f"value set on the database role or database applies too. Narrow the query "
            f"(a smaller depth or a tighter filter), or raise the bound."
        )


def resolve_statement_timeout_ms(
    explicit: int | None = None, *, environ: Mapping[str, str] | None = None
) -> int:
    """The bound to apply, in milliseconds; ``0`` means none.

    An *explicit* value (a constructor argument) wins over the environment and
    must be ``>= 0``. Otherwise :data:`ENV_VAR` is read; when it is unset or
    blank the default applies, and when it is not a non-negative integer the
    default applies too, with a warning — a fail-safe, not a silent unbounded.
    """
    if explicit is not None:
        if isinstance(explicit, bool) or not isinstance(explicit, int) or explicit < 0:
            raise ValueError(
                f"statement_timeout_ms must be a non-negative integer, got {explicit!r}"
            )
        return explicit
    env = os.environ if environ is None else environ
    raw = (env.get(ENV_VAR) or "").strip()
    if not raw:
        return DEFAULT_STATEMENT_TIMEOUT_MS
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        _log.warning(
            "%s=%r is not a non-negative integer of milliseconds; using the default %d ms",
            ENV_VAR,
            raw,
            DEFAULT_STATEMENT_TIMEOUT_MS,
        )
        return DEFAULT_STATEMENT_TIMEOUT_MS
    return value


def _current_timeout_ms(conn: Any) -> int | None:
    """The session's ``statement_timeout`` in ms, or None when it cannot be read."""
    row = conn.execute(_CURRENT_SQL).fetchone()
    if row is None:
        return None
    value = row["setting"] if isinstance(row, Mapping) else row[0]
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def apply_local_statement_timeout(conn: Any, timeout_ms: int) -> bool:
    """Bound the rest of *conn*'s open transaction to *timeout_ms*.

    Must run inside a transaction: ``SET LOCAL`` outside one is a no-op with a
    warning. Returns True when the bound was set, False when it was left alone
    (``timeout_ms == 0``, or the session already has a tighter non-zero value).
    A session value that cannot be read is treated as unbounded, so the bound
    is applied — the safe direction.
    """
    if timeout_ms <= 0:
        return False
    current = _current_timeout_ms(conn)
    if current is not None and 0 < current <= timeout_ms:
        return False
    # SET does not take bind parameters; ``int()`` makes the literal safe.
    conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
    return True


def is_statement_timeout(exc: BaseException) -> bool:
    """True when *exc* is Postgres cancelling a statement (SQLSTATE 57014)."""
    return getattr(exc, "sqlstate", None) == QUERY_CANCELED_SQLSTATE
