"""Suggestions resource — /v0/runs/suggest-register.

Returns asset registration suggestions aggregated across recent capsules.
Used by the dashboard Registry empty-state panel.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, Query
from starlette.concurrency import run_in_threadpool

from novafabric.server.auth import AuthContext
from novafabric.server.deps import get_capsule_dir, get_db_path
from novafabric.server.rbac import Role, require_role
from novafabric.server.read_limits import hold_files
from novafabric.server.resource_schemas import SuggestionsResponse
from novafabric.server.run_hold import hold_run_directory
from novafabric.server.schemas import answers

if TYPE_CHECKING:
    from novafabric.registry.suggestion_engine import RegistrationSuggestion

router = APIRouter(prefix="/runs", tags=["suggestions"])


@router.get(
    "/suggest-register",
    response_model=None,
    responses=answers(200, SuggestionsResponse, 409, 413),
)
async def get_registration_suggestions(
    capsule_limit: int = Query(default=10, ge=1, le=50),
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)] = None,  # type: ignore[assignment]
    db_path: Annotated[Path | None, Depends(get_db_path)] = None,
    _auth: Annotated[AuthContext, Depends(require_role(Role.reader))] = None,  # type: ignore[assignment]
) -> dict[str, Any]:
    """Aggregate asset registration suggestions across the most recent capsules.

    Skips assets already present in the registry — the configured one, or the
    default registry when ``server.db_path`` is unset (``db_path`` is then
    ``None``, which the engine reads as "do not filter"). ``total_capsules_analyzed``
    is the number of capsules read, at most ``capsule_limit``. 413 when a file of one
    of them is over a read limit: suggestions from the others would read as complete.
    """
    from novafabric._capsule_fs import iter_capsule_dirs
    from novafabric._paths import registry_db_path
    from novafabric.registry.suggestion_engine import (
        SuggestionEngine,
        analyzed_files,
        recent_capsules,
    )

    def analyze() -> tuple[list[RegistrationSuggestion], int]:
        for cdir in recent_capsules(capsule_dir, capsule_limit):
            hold_run_directory(cdir)
        hold_files(capsule_dir, analyzed_files(capsule_dir, capsule_limit))
        found = SuggestionEngine().analyze_recent(
            capsule_dir, db_path=db_path or registry_db_path(), limit=capsule_limit
        )
        return found, min(capsule_limit, len(iter_capsule_dirs(capsule_dir)))

    suggestions, analyzed = await run_in_threadpool(analyze)
    return {
        "total_capsules_analyzed": analyzed,
        "suggestions": [
            {
                "asset_type": s.asset_type,
                "detected_name": s.detected_name,
                "detected_version": s.detected_version,
                "confidence": s.confidence,
                "call_count": s.call_count,
                "draft_spec_yaml": s.draft_spec_yaml,
                "warnings": s.warnings,
            }
            for s in suggestions
        ],
    }
