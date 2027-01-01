"""Trust-surface route group — radar + redaction X-Ray (ADR-0173 / ADR-0174).

Exposes the two per-capsule trust projections that were previously CLI-only,
so a dashboard glyph — or any other consumer — has a data source.

Built by a factory so the caller injects its own auth dependency
(ADR-0183 §3): ``serve`` passes its shared-token ``verify_token`` closure;
``server`` can mount the same routes behind OIDC/RBAC. Landing as a router
rather than inline is the ADR-0183 strangler discipline — a frozen inline
count in ``serve/app.py`` enforces it.

**Same projection as the CLI.** These call the identical builders
``nova trust-radar`` and ``nova redaction-xray`` use. Two code paths
reporting a capsule's trust posture could disagree, and in the subsystem
whose entire job is stating what is *proven*, a disagreement is worse than
exposing nothing at all.

Read-only and derived: both compute from capsule bytes already on disk and
hold no state of their own.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_text
from novafabric.serve import off_loop
from novafabric.serve.hidden_names import HiddenNames
from novafabric.serve.shown_paths import full_paths


def build_trust_surfaces_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    resolve_capsule: Callable[[str, Path], Path],
    hold_proof: Callable[[Path, Request], Awaitable[None]] | None = None,
) -> APIRouter:
    """Router for ``/api/runs/{run_id}/trust-radar`` and ``…/redaction-xray``.

    *resolve_capsule* is injected rather than imported so this module does not
    depend on ``serve.app`` — which imports this one. *hold_proof* refuses a
    redaction proof over the server's read limits before it is parsed.
    """
    router = APIRouter(dependencies=[Depends(verify_token)])

    @router.get("/api/runs/{run_id}/trust-radar")
    async def get_trust_radar(run_id: str, request: Request) -> dict[str, Any]:
        """Trust guarantees for one capsule (ADR-0173).

        A guarantee the capsule cannot evidence is reported ``n/a``, never
        ``fail``: an unsealed capsule is *unverified*, not *failed*, and a
        missing NovaSeal profile means verification could not run rather than
        that it ran and failed.
        """
        from novafabric.trust.capsule_flags import flags_from_capsule
        from novafabric.trust.radar import build_trust_radar

        cdir = await off_loop.in_thread(resolve_capsule, run_id, capsule_dir)
        if hold_proof is not None:
            await hold_proof(cdir, request)
        async with off_loop.manifest_turn(request, cdir):
            radar = await off_loop.in_thread(
                lambda: build_trust_radar(flags_from_capsule(cdir), capsule_id=run_id)
            )
        body = radar.model_dump(mode="json")
        if not full_paths(request):
            hidden = HiddenNames()
            body["not_covered_by_seal"] = [
                hidden.capsule_file(path) for path in body["not_covered_by_seal"]
            ]
        return body

    @router.get("/api/runs/{run_id}/redaction-xray")
    async def get_redaction_xray(run_id: str, request: Request) -> dict[str, Any]:
        """Field-protection overlay for one capsule (ADR-0174).

        Paths and states only — a field **value** is never returned
        (ADR-0009). A capsule with no redaction proof yields an empty report
        rather than a 404: "nothing was scanned" is a real answer, not a missing
        resource. A proof that is present and unreadable, and every recorded
        masker error, is reported in ``masking_failures``.
        """
        from novafabric.compliance.export._seal_guard import broken_seal
        from novafabric.masking.xray import (
            XRayReport,
            build_field_xray,
            build_proof_xray,
            uncovered_proof_xray,
            unreadable_proof_xray,
        )
        from novafabric.trust.novaseal.capsule_verify import redaction_proof_not_covered

        cdir = await off_loop.in_thread(resolve_capsule, run_id, capsule_dir)
        if hold_proof is not None:
            await hold_proof(cdir, request)
        seal = await asyncio.to_thread(broken_seal, cdir)

        def answer(report: XRayReport) -> dict[str, Any]:
            body = {**report.model_dump(mode="json"), **seal.fields()}
            if seal.broken:
                body["coverage"] = None  # never "fully protected" over a broken seal
            return body

        if not os.path.lexists(cdir / "redaction-proof.json"):
            return answer(build_field_xray([], capsule_id=run_id))

        def proof_report() -> XRayReport:
            if redaction_proof_not_covered(cdir):
                return uncovered_proof_xray(run_id)
            try:
                proof = json.loads(
                    read_capsule_text(cdir, "redaction-proof.json", operation="nova serve")
                )
                return build_proof_xray(proof, capsule_id=run_id)
            except (OSError, ValueError, RecursionError, CapsuleEntryError):
                # Not a 500: a bad sidecar must not take the capsule detail view
                # down. Not an empty report either: that reads as nothing to hide.
                return unreadable_proof_xray(run_id)

        return answer(await off_loop.one_at_a_time(proof_report))

    return router
