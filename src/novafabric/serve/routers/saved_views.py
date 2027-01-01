# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Dashboard saved views as ADR-0130 ``nova view`` entries — ADR-0232 D4 (experimental).

    "Save this view" writes an ADR-0130 saved view containing the same
    ``QueryPlan``. No parallel persistence. … A saved view created in the
    dashboard is readable by ``nova view show`` and runnable by ``nova view run``.

So this router adds **no store of its own**: it reads and writes the same
``.novafabric/views/`` files ``nova view`` does, through
:mod:`novafabric.views` (save is fail-closed through the ADR-0129 parser).

- ``GET    /api/views``            — every view, each with a ``dashboard`` block
  when its query has a Runs-view form (else the reason it has none).
- ``POST   /api/views``            — save the Runs view state as a view.
- ``DELETE /api/views/{view_id}``  — remove one (``nova view rm``).

## How the Runs view maps onto a query object

=============== ==============================================================
Runs view       ADR-0129 query object
=============== ==============================================================
filter bar ``f`` ``where`` — the predicates :func:`parse_filter_bar` compiles
status chip     one more ``status = <chip>`` predicate (the bar's ``status:``)
scope           ``scope`` (``node`` omitted)
date window     ``since`` / ``until``
sort            ``display.sort`` (advisory, ADR-0130 I3)
search ``q``    **not saved** — free-text search over run ids/commands is not
                expressible in ``nova query``, and saving it would be a second,
                unreviewed query surface (ADR-0232 D1). The UI says so.
=============== ==============================================================

``select`` is ``count()``: the dashboard lists the runs, and ``nova view run``
counts the rows the same predicates match — the same check the filter bar's
``cli_equivalent`` offers.

Reading back, a view's predicates become filter-bar text again (``dim:value``,
``-dim:value``). A view saved by the CLI with a predicate the bar cannot express
(``IN``, a comparison) is listed with ``dashboard: null`` and the reason, never
silently approximated.

Writes are ``operate`` scope (they change project files, not evidence) and are
recorded in the dashboard audit log.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from novafabric._command_line import nova_command
from novafabric.serve import off_loop
from novafabric.serve import refusal_descriptions as about_refusal
from novafabric.serve.mutation_audit import refusal_recorder
from novafabric.serve.reader_text import clean_record, shows_all
from novafabric.serve.reports import MAX_LISTED_ROWS
from novafabric.serve.shown_paths import full_paths, shown_path, shown_record, shown_text
from novafabric.serve.view_ids import shown_view_id, stored_view_ref
from novafabric.support_bundle._redact import REDACTED

#: Tag every dashboard-saved view carries, so `nova view list` shows its origin.
DASHBOARD_TAG: Final[str] = "dashboard:runs"

#: Runs-view sort ↔ advisory display sort.
_SORT_TO_DISPLAY: Final[dict[str, tuple[str, str]]] = {
    "newest": ("created_at", "desc"),
    "oldest": ("created_at", "asc"),
    "longest": ("duration_ms", "desc"),
    "shortest": ("duration_ms", "asc"),
}
_DISPLAY_TO_SORT: Final[dict[tuple[str, str], str]] = {
    v: k for k, v in _SORT_TO_DISPLAY.items()
}

_FILTER_WITHHELD: Final = (
    "the filter of this view holds text that is withheld for this credential"
)

_NOT_APPLICABLE: Final = (
    "this view cannot be applied in the filter bar; `nova view list` shows its id, "
    "and `nova view run` says why"
)

#: How long one listing may be cleaned for, as each console read is bounded.
CLEANING_SECONDS: float = 10.0

_TOO_SLOW: Final = (
    "the saved views took too long to check for this credential; "
    "`nova view list` reads them"
)

_STATUS_CHIPS: Final[frozenset[str]] = frozenset(
    {"all", "running", "success", "failure", "partial", "error", "aborted"}
)


class SaveViewRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    f: str = Field(default="", max_length=2000)
    scope: Literal["node", "root", "tree"] = "node"
    since: str = Field(default="", max_length=64)
    until: str = Field(default="", max_length=64)
    status: str = "all"
    sort: Literal["newest", "oldest", "longest", "shortest"] = "newest"
    description: str | None = Field(default=None, max_length=500)
    overwrite: bool = False


class ViewsListResponse(BaseModel):
    views_dir: str
    views: list[dict[str, Any]]
    warnings: list[str]
    #: True when there are more view files than one answer lists; a warning says so too.
    truncated: bool


class SaveViewResponse(BaseModel):
    ok: bool
    path: str
    view: dict[str, Any]


class DeleteViewResponse(BaseModel):
    ok: bool
    deleted: str


def _quote(value: str) -> str:
    return f'"{value}"' if any(c.isspace() for c in value) or value == "" else value


def dashboard_state(view: Any) -> tuple[dict[str, Any] | None, str | None]:
    """The Runs-view state a saved view reproduces, or ``(None, reason)``."""
    from novafabric.query.errors import QueryParseError
    from novafabric.query.parser import validate_query_object

    try:
        plan = validate_query_object(view.query, source=f"saved view {view.view_id!r}")
    except QueryParseError as exc:
        return None, f"the stored query no longer compiles: {exc}"
    terms: list[str] = []
    for pred in plan.where:
        if pred.op == "=" and pred.value is not None:
            terms.append(f"{pred.dimension}:{_quote(pred.value)}")
        elif pred.op == "!=" and pred.value is not None:
            terms.append(f"-{pred.dimension}:{_quote(pred.value)}")
        else:
            command = nova_command("nova view run", view.view_id)
            return None, (
                f"predicate '{pred.normalized()}' has no filter-bar form; "
                f"run it with `{command}`"
            )
    sort = "newest"
    display = getattr(view, "display", None)
    if display is not None and display.sort:
        key = (display.sort[0].field, display.sort[0].order)
        sort = _DISPLAY_TO_SORT.get(key, "newest")
    scope = getattr(plan, "scope", None)
    scope_value = getattr(scope, "value", scope) or "node"
    return {
        "f": " ".join(terms),
        "scope": scope_value,
        "since": view.query.get("since") or "",
        "until": view.query.get("until") or "",
        "status": "all",
        "sort": sort,
    }, None


def build_saved_views_router(
    verify_token: Callable[..., Any],
    *,
    audit_append: Callable[..., dict[str, Any]],
    views_dir: Callable[[], Path] | None = None,
) -> APIRouter:
    """``views_dir`` resolves the directory per request (default: the same one
    ``nova view`` uses — ``$NOVAFABRIC_VIEWS_DIR`` or ``./.novafabric/views``)."""
    from novafabric.views import default_views_dir

    resolve_dir = views_dir or default_views_dir
    router = APIRouter(tags=["saved-views"])
    record_refusal = refusal_recorder(verify_token)

    def _view_payload(
        view: Any, *, full: bool, check: Callable[[], None] | None = None
    ) -> dict[str, Any]:
        from novafabric.views import view_hash
        from novafabric.views.model import view_definition

        state, reason = dashboard_state(view)
        document = view.to_document()  # JSON values only, unlike ``view.query``
        payload = {
            "view_id": view.view_id,
            "name": view.name,
            "description": view.description,
            "tags": view.tags or [],
            "query": document["query"],
            "created_at": view.created_at,
            "updated_at": view.updated_at,
            "view_hash": view_hash(view),
            "dashboard": state,
            "dashboard_unavailable_reason": reason,
            "cli_equivalent": nova_command("nova view run", view.view_id),
        }
        if full:
            return payload
        shown: dict[str, Any] = clean_record(payload, check=check)
        view_id = shown_view_id(view.view_id, view.name)
        if view_id != view.view_id:
            # The command and a reason name the stored id.
            shown["view_id"] = view_id
            shown["cli_equivalent"] = REDACTED
            if state is None:
                shown["dashboard_unavailable_reason"] = _NOT_APPLICABLE
        if shown["dashboard"] != state or (state is None and shown["query"] != payload["query"]):
            # A cleaned filter would select other runs than the view does, and
            # the reason a query has no filter form can quote the query.
            shown["dashboard"] = None
            shown["dashboard_unavailable_reason"] = _FILTER_WITHHELD
        display = {"display": document.get("display")}
        if (
            not shows_all(view_definition(document), shown, check=check)
            or clean_record(display, check=check) != display  # hashed, not listed
        ):
            shown["view_hash"] = REDACTED  # it would confirm a guess of what is withheld
        return shown

    @router.get(
        "/api/views",
        operation_id="dashboardListSavedViews",
        responses={200: {"model": ViewsListResponse}, 504: {"description": _TOO_SLOW}},
        response_model=None,
        dependencies=[Depends(verify_token)],
    )
    async def list_saved_views(request: Request) -> dict[str, Any]:
        from novafabric.views import count_view_files, list_views

        base = resolve_dir()
        views, warnings = await asyncio.to_thread(list_views, base, most=MAX_LISTED_ROWS)
        full = full_paths(request)
        truncated = count_view_files(base) > MAX_LISTED_ROWS
        if not full:
            # A warning about a file names it, and the name is the id of its view.
            # Only the note that says so names no file. ``truncated`` comes from a second
            # count, so it does not tell that the last warning is that note.
            more = [w for w in warnings[-1:] if w.startswith("only the first")]
            unreadable = len(warnings) - len(more)
            counted = f"{unreadable} view file(s) cannot be read; `nova view list` names them"
            warnings = ([counted] if unreadable else []) + more
        deadline = time.monotonic() + CLEANING_SECONDS

        def check() -> None:
            if time.monotonic() > deadline:
                raise TimeoutError

        try:
            listed = await asyncio.to_thread(
                lambda: [_view_payload(v, full=full, check=check) for v in views]
            )
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=_TOO_SLOW) from exc
        # The stored order is that of the stored ids, so it would place a withheld one.
        listed.sort(key=lambda v: v["view_id"])
        return {
            "views_dir": shown_path(base, full=full),
            "views": listed,
            "warnings": warnings,
            "truncated": truncated,
        }

    @router.post(
        "/api/views",
        operation_id="dashboardSaveView",
        responses={200: {"model": SaveViewResponse}},
        response_model=None,
    )
    @record_refusal("view_save", about_refusal.save_view, say=about_refusal.refused_view)
    async def save_saved_view(
        request: Request,
        body: SaveViewRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        from novafabric.capsule._held import HeldOutputError
        from novafabric.query import QueryParseError, parse_filter_bar
        from novafabric.views import (
            DisplayPrefs,
            SavedView,
            SortKey,
            ViewError,
            ViewExistsError,
            save_view,
            slugify_view_name,
        )

        if body.status not in _STATUS_CHIPS:
            raise HTTPException(status_code=422, detail=f"unknown status {body.status!r}")
        text = body.f.strip()
        if body.status != "all":
            text = f"{text} status:{body.status}".strip()
        try:
            predicates = parse_filter_bar(text) if text else ()
        except QueryParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            view_id = slugify_view_name(body.name)
        except ViewError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        query: dict[str, Any] = {"select": ["count()"]}
        if predicates:
            query["where"] = [p.normalized() for p in predicates]
        if body.scope != "node":
            query["scope"] = body.scope
        if body.since:
            query["since"] = body.since
        if body.until:
            query["until"] = body.until
        field, order = _SORT_TO_DISPLAY[body.sort]
        view = SavedView(
            view_id=view_id,
            name=body.name.strip(),
            query=query,
            created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            created_by=f"dashboard:{actor_fp}",
            description=body.description,
            display=DisplayPrefs(sort=[SortKey(field=field, order=order)]),  # type: ignore[arg-type]
            tags=[DASHBOARD_TAG],
        )
        base = resolve_dir()
        try:
            # In a thread: the hold check can read every capsule manifest.
            path = await off_loop.in_thread(save_view, view, base, force=body.overwrite)
        except HeldOutputError as exc:  # may name a damaged hold or lock store by path
            detail = shown_record(str(exc), full=full_paths(request))
            raise HTTPException(status_code=409, detail=detail) from exc
        except ViewExistsError as exc:
            detail = shown_text(str(exc), base, full=full_paths(request))
            raise HTTPException(status_code=409, detail=detail) from exc
        except QueryParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ViewError as exc:
            detail = shown_text(str(exc), base, full=full_paths(request))
            raise HTTPException(status_code=422, detail=detail) from exc
        audit_append(
            action="view_save",
            args={"view_id": view_id, "query": query, "overwrite": body.overwrite},
            cli_equivalent=nova_command("nova view show", view_id),
            actor_token_fp=actor_fp,
            resource=f"view:{view_id}",
        )
        from novafabric.views import load_view

        full = full_paths(request)
        saved = _view_payload(load_view(view_id, base), full=full)
        return {
            "ok": True,
            # The file is named after the id.
            "path": shown_path(path, full=full) if saved["view_id"] == view_id else REDACTED,
            "view": saved,
        }

    @router.delete(
        "/api/views/{view_id}",
        operation_id="dashboardDeleteView",
        responses={200: {"model": DeleteViewResponse}},
        response_model=None,
    )
    @record_refusal("view_delete", about_refusal.delete_view, say=about_refusal.refused_view)
    async def delete_saved_view(
        request: Request,
        view_id: str,
        actor_fp: str = Depends(verify_token),
    ) -> dict[str, Any]:
        from novafabric.views import ViewError, ViewNotFoundError, delete_view
        from novafabric.views.model import is_valid_view_id

        if not is_valid_view_id(view_id):
            raise HTTPException(status_code=422, detail="invalid view id")
        base = resolve_dir()
        full = full_paths(request)
        stored = await asyncio.to_thread(stored_view_ref, view_id, base, most=MAX_LISTED_ROWS)
        try:
            # In a thread: it waits for a save in progress.
            path = await off_loop.in_thread(delete_view, stored, base, by_id_only=True)
        except ViewNotFoundError as exc:
            # The message lists the ids of other views.
            told_ids = shown_text(str(exc), base, full=False)  # never the views directory
            detail = told_ids if full else "no saved view has this id"
            raise HTTPException(status_code=404, detail=detail) from exc
        except ViewError as exc:  # a linked views directory
            detail = shown_text(str(exc), base, full=full)
            raise HTTPException(status_code=422, detail=detail) from exc
        audit_append(
            action="view_delete",
            args={"view_id": stored},
            cli_equivalent=nova_command("nova view rm", stored),
            actor_token_fp=actor_fp,
            resource=f"view:{stored}",
        )
        # A file named otherwise than the caller asked would tell them its name.
        told = full or path.stem == view_id
        return {"ok": True, "deleted": shown_path(path, full=full) if told else REDACTED}

    return router
