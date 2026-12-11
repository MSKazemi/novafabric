"""Admin API-keys read endpoint for the dashboard console (ADR-0193 slice 2).

Serves a read-only, secret-free projection of the API-key store for the
Layer A/B dashboard admin console. Create/revoke/rotate are deliberately NOT
here — those mutating flows live behind the RBAC-gated ``/v0/api-keys`` server
resource. This router only reads.

Built by a factory so the caller injects its own auth dependency
(ADR-0183 pattern): ``serve`` passes its shared-token ``verify_token`` closure.

Response shape (exact):

    {
      "keys": [
        {
          "key_id": str, "owner": str, "roles": [str],
          "workspace": str|null, "created_at": str,
          "expires_at": str|null, "last_used_at": str|null,
          "revoked_at": str|null, "status": "active"|"revoked"|"expired"
        }
      ],
      "total": int,       # true COUNT(*) of all keys, not len(keys)
      "truncated": bool   # true when total > len(keys) (ADR-0199 bound)
    }

``limit`` (default 500, max 2000) bounds the page at the SQL layer.
Never hashes, never secrets. Empty or missing DB →
``{"keys": [], "total": 0, "truncated": false}`` (never a 500). The key-store
read path needs no PyJWT, so a ``novafabric[serve]`` install lists real keys.

A store that exists but cannot be read (a corrupt file, no permission, a
directory) is still a 200, never a 500, but it is never reported as empty:
``{"keys": null, "total": null, "truncated": false, "error": "key store
unreadable (details in the server log, error ref …)"}`` (decision A36). "No
keys" about a store nobody read would tell an operator there is nothing to
revoke.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query

from novafabric.serve.safe_errors import client_error_text

#: The ``error`` text an unreadable key store is reported with (its prefix; a
#: log reference follows).
KEY_STORE_UNREADABLE = "key store unreadable"

_ROW_FIELDS = (
    "key_id",
    "owner",
    "roles",
    "workspace",
    "created_at",
    "expires_at",
    "last_used_at",
    "revoked_at",
)


class KeyStoreUnreadableError(Exception):
    """The API-key store exists but could not be read; the cause is chained."""


def read_api_key_rows(
    db_path: Path | None, limit: int | None = None
) -> list[dict[str, Any]]:
    """Secret-free projection of the API-key store, failing loudly.

    Each row carries only the metadata fields in ``_ROW_FIELDS`` plus a
    derived ``status`` (``active``/``revoked``/``expired`` via
    :func:`novafabric.server.api_keys.key_status`). ``limit`` (optional)
    is pushed into the store's SQL read (ADR-0199). Never hashes, never
    secrets. A missing store is ``[]`` (no keys were ever created there).

    Raises:
        KeyStoreUnreadableError: the store exists but could not be read.
    """
    if db_path is None or not Path(db_path).exists():
        return []

    from novafabric.server.api_keys import key_status, list_keys  # noqa: PLC0415

    try:
        rows = list_keys(db_path=Path(db_path), limit=limit)
        keys: list[dict[str, Any]] = []
        for row in rows:
            projected = {field: row.get(field) for field in _ROW_FIELDS}
            projected["status"] = key_status(row)
            keys.append(projected)
    except Exception as exc:  # noqa: BLE001 — any read failure is the same answer
        raise KeyStoreUnreadableError("API-key store could not be read") from exc
    return keys


def api_key_rows(
    db_path: Path | None, limit: int | None = None
) -> list[dict[str, Any]]:
    """:func:`read_api_key_rows`, with an unreadable store read as ``[]``.

    Kept for the API-key inventory report, which has no way to say
    "unreadable" yet. The admin console route does not use it: it reports an
    unreadable store as one (decision A36).
    """
    try:
        return read_api_key_rows(db_path, limit=limit)
    except KeyStoreUnreadableError:
        return []


def _read_count(db_path: Path | None) -> int:
    """Total keys in the store; a missing store is 0.

    Raises:
        KeyStoreUnreadableError: the store exists but could not be read.
    """
    if db_path is None or not Path(db_path).exists():
        return 0

    from novafabric.server.api_keys import count_keys  # noqa: PLC0415

    try:
        return count_keys(db_path=Path(db_path))
    except Exception as exc:  # noqa: BLE001 — any read failure is the same answer
        raise KeyStoreUnreadableError("API-key store could not be counted") from exc


def build_admin_keys_router(
    verify_token: Callable[..., Any],
    *,
    db_path: Path | None,
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(verify_token)], tags=["admin-keys"])

    @router.get("/api/admin/api-keys")
    async def admin_api_keys(
        limit: int = Query(default=500, ge=1, le=2000),
    ) -> dict[str, Any]:
        try:
            keys = read_api_key_rows(db_path, limit=limit)
            total = _read_count(db_path)
        except KeyStoreUnreadableError as exc:
            # 200, as documented ("never a 500"), but never "0 keys": the list
            # and the count are unknown, and the reason is named.
            ref_text = client_error_text(exc, where="reading the API-key store")
            return {
                "keys": None,
                "total": None,
                "truncated": False,
                "error": f"{KEY_STORE_UNREADABLE}: {ref_text}",
            }
        return {"keys": keys, "total": total, "truncated": total > len(keys)}

    return router
