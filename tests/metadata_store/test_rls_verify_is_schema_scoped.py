"""The isolation verifiers judge the store's own tables, not same-named tables elsewhere.

``verify_force_rls`` and ``verify_policy_text`` matched catalog rows by table name
only and built a dict from them, so the last row won. With a second schema holding a
table named ``runs`` (another deployment sharing the database, a copy left by a
migration), that table's settings could stand in for the store's: a correctly
configured shadow table made an unprotected real one pass. Both now look only at
the schema the store uses (``current_schema()``, or an explicit ``schema=``).

The fake connection returns every row it is given, whatever the SQL filters, so the
result depends on the verifier's own schema check.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.metadata_store.rls import (
    CANONICAL_POLICY_QUAL,
    verify_force_rls,
    verify_policy_text,
)

OK = CANONICAL_POLICY_QUAL


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _Conn:
    def __init__(self, current_schema: str | None, rows: list[tuple[Any, ...]]) -> None:
        self.current_schema = current_schema
        self.rows = rows
        self.params: list[Any] = []

    def execute(self, sql: str, params: Any = None) -> _Result:
        if "current_schema()" in sql:
            return _Result([(self.current_schema,)])
        self.params.append(params)
        return _Result(self.rows)


# (nspname, relname, relrowsecurity, relforcerowsecurity)
_OURS_OPEN = ("public", "runs", False, False)
_SHADOW_FORCED = ("shadow", "runs", True, True)


@pytest.mark.parametrize(
    "rows", [[_OURS_OPEN, _SHADOW_FORCED], [_SHADOW_FORCED, _OURS_OPEN]]
)
def test_a_forced_table_in_another_schema_does_not_mask_ours(
    rows: list[tuple[Any, ...]],
) -> None:
    result = verify_force_rls(_Conn("public", rows), ("runs",))  # type: ignore[arg-type]
    assert result == {"runs": False}


def test_our_forced_table_passes_beside_an_open_shadow() -> None:
    rows = [("public", "runs", True, True), ("shadow", "runs", False, False)]
    assert verify_force_rls(_Conn("public", rows), ("runs",)) == {"runs": True}  # type: ignore[arg-type]


def test_a_table_only_in_another_schema_is_missing_not_passing() -> None:
    result = verify_force_rls(_Conn("public", [_SHADOW_FORCED]), ("runs",))  # type: ignore[arg-type]
    assert "runs" not in result  # callers read a missing key as a failure


def test_an_explicit_schema_wins_over_current_schema() -> None:
    conn = _Conn("public", [_OURS_OPEN, _SHADOW_FORCED])
    assert verify_force_rls(conn, ("runs",), schema="shadow") == {"runs": True}  # type: ignore[arg-type]
    assert conn.params[-1] == (["runs"], "shadow")


def test_no_current_schema_returns_nothing() -> None:
    conn = _Conn(None, [_OURS_OPEN, _SHADOW_FORCED])
    assert verify_force_rls(conn, ("runs",)) == {}  # type: ignore[arg-type]
    assert verify_policy_text(conn, ("runs",)) == {}  # type: ignore[arg-type]
    assert conn.params == []  # nothing else was queried


def _pol(
    schema: str, qual: str, withcheck: str | None, *, name: str = "tenant_isolation",
    permissive: bool | None = True, table: str = "runs",
) -> tuple[Any, ...]:
    # (nspname, relname, polname, polpermissive, qual, withcheck)
    return (schema, table, name, permissive, qual, withcheck)


@pytest.mark.parametrize(
    "rows",
    [
        [_pol("public", "true", "true"), _pol("shadow", OK, OK)],
        [_pol("shadow", OK, OK), _pol("public", OK, "true")],
    ],
)
def test_a_canonical_policy_in_another_schema_does_not_mask_ours(
    rows: list[tuple[Any, ...]],
) -> None:
    result = verify_policy_text(_Conn("public", rows), ("runs",))  # type: ignore[arg-type]
    assert result == {"runs": False}


def test_our_canonical_policy_passes() -> None:
    rows = [_pol("public", OK, OK), _pol("shadow", "true", "true")]
    assert verify_policy_text(_Conn("public", rows), ("runs",)) == {"runs": True}  # type: ignore[arg-type]


# ── a second permissive policy is ORed in and opens every tenant's rows ───────


@pytest.mark.parametrize(
    "rows",
    [
        [_pol("public", OK, OK), _pol("public", "true", "true", name="backdoor")],
        [_pol("public", "true", None, name="read_all"), _pol("public", OK, OK)],
        [_pol("public", OK, OK), _pol("public", "true", "true", name="x", permissive=None)],
    ],
)
def test_another_permissive_policy_fails_the_table(rows: list[tuple[Any, ...]]) -> None:
    result = verify_policy_text(_Conn("public", rows), ("runs",))  # type: ignore[arg-type]
    assert result == {"runs": False}


def test_a_restrictive_extra_policy_only_narrows_and_passes() -> None:
    rows = [
        _pol("public", OK, OK),
        _pol("public", "(deleted_at IS NULL)", None, name="live_only", permissive=False),
    ]
    assert verify_policy_text(_Conn("public", rows), ("runs",)) == {"runs": True}  # type: ignore[arg-type]


def test_a_permissive_policy_in_another_schema_or_table_does_not_count() -> None:
    rows = [
        _pol("public", OK, OK),
        _pol("shadow", "true", "true", name="backdoor"),
        _pol("public", OK, OK, table="capsules"),
        _pol("public", "true", "true", name="backdoor", table="capsules"),
    ]
    result = verify_policy_text(_Conn("public", rows), ("runs", "capsules"))  # type: ignore[arg-type]
    assert result == {"runs": True, "capsules": False}


def test_an_extra_policy_without_tenant_isolation_is_missing_not_passing() -> None:
    rows = [_pol("public", "true", "true", name="backdoor")]
    result = verify_policy_text(_Conn("public", rows), ("runs",))  # type: ignore[arg-type]
    assert "runs" not in result  # callers read a missing key as a failure


def test_the_schema_is_bound_not_interpolated() -> None:
    conn = _Conn("weird'schema", [])
    verify_policy_text(conn, ("runs", "capsules"))  # type: ignore[arg-type]
    assert conn.params == [(["runs", "capsules"], "weird'schema")]
