"""Named exception classes for the offline metrics query DSL (ADR-0129)."""

from __future__ import annotations


class QueryError(Exception):
    """Base class for all `nova query` errors."""


class QueryParseError(QueryError):
    """A query failed allow-list validation before any storage access.

    Raised for any field, operator, function, metric, or clause outside the
    closed allow-list of ``the private design/spec/capsule-query-dsl-v0.md`` — the query
    fails closed with the offending token named.
    """


class QueryIndexError(QueryError):
    """Building the derived index from the capsule directory failed.

    Index-build failure degrades to a clear error, never a silent wrong
    answer (ADR-0129 D3).
    """


class QueryExecutionError(QueryError):
    """Executing a parsed query failed (e.g. group-cardinality cap exceeded)."""


class UnknownQueryEngineError(QueryError, ValueError):
    """The index engine asked for is not one this version has. The text names it only."""


class QueryNotReadyError(QueryError):
    """A bounded scan read as many new capsules as it may, and more are left.

    Those it read are in the row cache, so asking again gets further. *done* of the
    *total* runs the query needs are in it.
    """

    def __init__(self, message: str, *, done: int, total: int) -> None:
        super().__init__(message)
        self.done = done
        self.total = total
