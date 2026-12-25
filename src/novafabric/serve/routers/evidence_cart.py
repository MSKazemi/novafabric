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
"""Evidence-cart export — ADR-0239 D3/D5/D6/D8 (experimental).

``POST /api/evidence/cart/export`` turns the dashboard's session cart (a list of
**references**, held in the browser — D7) into **one** signed Evidence Bundle,
through the shipped pieces and nothing new:

* :meth:`novafabric.evidence.cart.EvidenceCart.resolve` reads every reference
  **once**, at one read point (D2), carrying unresolvable items *marked*, never
  dropped, and attaching active legal holds (D8);
* :class:`novafabric.evidence.bundle.CapsuleSetBundleBuilder` writes the bundle
  (ADR-0011 Amendment 1), with the curation record as a hashed ``curation.json``
  artifact (D5) — so the shipped ``nova verify`` checks it unmodified.

``POST /api/evidence/cart/preview`` is the same export up to the first write: what would be
signed for each capsule, with which key, and which files the export creates. It writes
nothing. Its ``expect`` value, sent back with the export, refuses the export (409) when a
capsule or the signing key is no longer the one the preview showed.

## Why each guard exists

* **``admin`` scope (D6).** Classified in ``serve.authz.ROUTE_SCOPES``; export
  takes evidence out of the system, the highest-consequence non-destructive
  action the dashboard offers.
* **No unaudited export.** The bundle is built in a private folder inside the
  evidence folder (``evidence.workspace``), the hash-chained ``evidence.export``
  entry (``audit.AuditLog``) is appended, and only then is the file moved into
  place. If the chained entry cannot be written the partial bundle is deleted and
  the export answers 503: an evidence export the audit trail cannot account for is
  exactly what D6 exists to prevent. The Layer-B dashboard audit (``serve.audit``)
  records it as well, so it shows in the Audit tab.
* **Unresolved is never silent (spec §2.1).** If any reference does not resolve
  the export stops with 409 and the per-item reasons, unless the caller sets
  ``accept_unresolved`` — in which case the omissions are recorded in
  ``curation.json``. There is no path that yields a silently smaller bundle.
* **Bounded (spec §2.1).** At most :data:`MAX_CART_ITEMS` items and
  :data:`MAX_CART_CAPSULE_BYTES` of capsule content per export, and one export
  at a time per server (429 otherwise): the build is synchronous file IO and
  zip compression, and two concurrent 256 MiB builds would starve the
  dashboard.
* **Holds are disclosed, never touched (D8).** Held evidence exports; the
  manifest carries per-item hold ids and a top-level
  ``contains_held_evidence``. Nothing here places, releases or modifies a hold.

## Scope of this slice — what resolves

``run`` and ``capsule`` items resolve to a capsule directory. The other cart
kinds (``lineage_query``, ``diff``, ``chart``, ``policy_decision``,
``audit_record``) have **no resolver yet**; they are accepted into the cart and
reported as unresolved with that reason, so the operator sees exactly what the
bundle does not contain. D4 (a chart carries its view state and query) is
**planned**.

A **one-run cart is exported** like any other: ``CapsuleSetBundleBuilder`` writes
``subject`` as the single-object form the schema allows (the array form needs
two or more), so the bundle validates and verifies. A cart that resolves to
*no* capsule is still refused (422).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, FailFast, Field

from novafabric import _paths as _nf_paths
from novafabric._capsule_fs import CapsuleEntryError, CapsuleLinkError, resolve_capsule_root
from novafabric._command_line import nova_command
from novafabric._safe_path import fsync_dir, fsync_file
from novafabric.retention.holds import HoldLocations
from novafabric.serve.mutation_audit import Call, refusal_recorder
from novafabric.serve.safe_errors import client_error_text

if TYPE_CHECKING:
    from novafabric.evidence.cart import CartItem, ResolvedCart
    from novafabric.evidence.signing import LocalSigner

logger = logging.getLogger(__name__)

#: Hard cap on references per export (spec §2.1 "item count … bounded").
MAX_CART_ITEMS: Final[int] = 50

#: Hard cap on the summed size of the capsule directories one export copies.
#: 256 MiB keeps a synchronous in-request build well inside the dashboard's
#: request budget on a laptop disk; a larger set is a CLI job.
MAX_CART_CAPSULE_BYTES: Final[int] = 256 * 1024 * 1024

#: Kinds that resolve to a capsule directory in this slice.
RESOLVABLE_KINDS: Final[frozenset[str]] = frozenset({"run", "capsule"})

#: Environment override for the hash-chained audit log (same variable the
#: server's insecure-mode audit honours).
AUDIT_LOG_PATH_ENV: Final[str] = "NOVAFABRIC_AUDIT_LOG_PATH"


class CartItemIn(BaseModel):
    """One cart reference as the browser holds it (spec §1)."""

    kind: str = Field(max_length=32)
    ref: str = Field(min_length=1, max_length=512)
    added_at: str = Field(min_length=1, max_length=64)
    added_by: str | None = Field(default=None, max_length=256)
    added_from: str | None = Field(default=None, max_length=2048)
    note: str | None = Field(default=None, max_length=2000)


class CartSelection(BaseModel):
    #: Joined into the bundle's file name, so one plain segment only.
    cart_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    items: Annotated[list[CartItemIn], FailFast()] = Field(default_factory=list)
    #: Proceed when some references did not resolve, recording the omissions.
    accept_unresolved: bool = False
    #: Refuse the export (409) when any capsule carries no ``.seal``. Default: it exports.
    require_seal: bool = False


class CartExpectedItem(BaseModel):
    """One reference as the preview resolved it; ``digest`` null when it did not resolve."""

    kind: str = Field(max_length=32)
    ref: str = Field(max_length=512)
    digest: str | None = Field(default=None, max_length=128)


class CartExpect(BaseModel):
    """What a preview showed. The export refuses to sign anything else."""

    #: ``null``: the server had no signing key, and the export creates one.
    signing_key_id: str | None = Field(default=None, max_length=128)
    items: list[CartExpectedItem] = Field(default_factory=list, max_length=MAX_CART_ITEMS)


class CartExportRequest(CartSelection):
    confirmed: bool = False
    #: The ``expect`` of a preview. Default: export what the cart resolves to now.
    expect: CartExpect | None = None


class CartSigningKey(BaseModel):
    #: ``create``: there is no key yet, so its id is not known before the export.
    action: Literal["use", "create"]
    key_id: str | None
    path: str
    public_key_path: str


class CartPlannedFile(BaseModel):
    path: str
    what: str


class CartPlannedCapsule(BaseModel):
    ref: str
    run_id: str | None = None
    #: The digest the run statement signs.
    capsule_hash: str | None = None
    #: Predicate types of the statements signed for this capsule.
    statements: list[str] = Field(default_factory=list)
    #: Files the seal does not cover: named in the bundle, not carried.
    left_out: list[str] = Field(default_factory=list)
    #: Why the export would refuse this capsule, and with it the whole cart.
    problem: str | None = None


class CartPreviewResponse(BaseModel):
    exportable: bool
    signing_key: CartSigningKey
    creates: list[CartPlannedFile]
    appends_to: list[CartPlannedFile]
    capsules: list[CartPlannedCapsule]
    #: Predicate types of the statements signed once, over the whole bundle.
    bundle_statements: list[str]
    unresolved: list[dict[str, Any]]
    contains_held_evidence: bool
    legal_holds: list[str]
    legal_hold_status_unknown_count: int
    #: What only the export itself decides.
    not_checked: list[str]
    expect: CartExpect


class CartExportResponse(BaseModel):
    ok: bool
    bundle_path: str
    bundle_sha256: str
    size_bytes: int
    item_count: int
    capsule_count: int
    unresolved: list[dict[str, Any]]
    contains_held_evidence: bool
    audit_entry_hash: str
    cli_verify: str


def _audit_unavailable() -> JSONResponse:
    """503 for an export whose hash-chained audit entry could not be written."""
    return JSONResponse(
        status_code=503,
        content={
            "error": "audit_unavailable",
            "detail": (
                "the hash-chained audit entry could not be written, so no bundle "
                "was kept; an unaudited evidence export is refused (ADR-0239 D6)"
            ),
            "remedy": f"make the audit log writable or set {AUDIT_LOG_PATH_ENV}",
        },
    )


def _audit_log_path() -> Path:
    from novafabric.audit import resolve_audit_log_path

    return resolve_audit_log_path()


def _default_key_path() -> Path:
    return _nf_paths.local_key_path()


def _ensure_signing_key(key_path: Path) -> bool:
    """Return True when the default key had to be generated (same rule as the
    per-run export: a missing *default* key is auto-generated and disclosed)."""
    if key_path.exists():
        return False
    from novafabric.evidence.signing import ensure_signing_key

    # Mode 0600 from the first byte, atomic, never through a link (review server-01).
    ensure_signing_key(key_path)
    return True


def _dir_bytes(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


#: How many ``-N`` suffixes one export tries before giving up on a free name.
MAX_NAME_ATTEMPTS: Final[int] = 100


def _free_bundle_path(out_dir: Path, stem: str) -> Path:
    """``<stem>.zip`` in *out_dir*, or ``<stem>-N.zip`` when that name is taken.

    The name has one-second resolution, so the same cart exported twice within a
    second named the same file, and ``os.replace`` silently swapped the first,
    already audited bundle for the second. A name that exists (or has a partial
    build beside it) is never reused; the caller holds the single-flight lock,
    so no other export of this server can take the name before it is used.

    Raises:
        HTTPException: 409 when every candidate name is taken.
    """
    for n in range(1, MAX_NAME_ATTEMPTS + 1):
        candidate = out_dir / (f"{stem}.zip" if n == 1 else f"{stem}-{n}.zip")
        partial = candidate.with_suffix(".zip.partial")
        if not (os.path.lexists(candidate) or os.path.lexists(partial)):
            return candidate
    raise HTTPException(
        status_code=409,
        detail=(
            f"{MAX_NAME_ATTEMPTS} bundles named for this cart and second already exist; "
            "retry in a second"
        ),
    )


class _NotResolvable(Exception):
    """A cart kind with no resolver in this slice."""


def _refusal_reason(exc: CapsuleEntryError) -> str:
    """Why a capsule's Merkle root was refused, naming capsule-relative links only."""
    if isinstance(exc, CapsuleLinkError) and exc.links:
        shown = ", ".join(exc.links[:20])
        return f"holds {len(exc.links)} symlink(s), which are never followed: {shown}"
    return "a capsule file is not a regular file (a FIFO, socket or device)"


def _refusal_detail(refused: list[str]) -> str:
    """One 422 detail listing every refused cart capsule; no server paths."""
    return (
        f"{len(refused)} cart capsule(s) cannot be exported: "
        + "; ".join(refused[:20])
        + ". Replace links with regular files or remove them, then export again."
    )


def _capsule_refusal(exc: Exception) -> tuple[int, str, str | None]:
    """``(status, reason, capsule name)`` for a capsule the bundle builder refuses.

    The reason is fixed text: the exception's own can carry a server path.
    """
    from novafabric.compliance.export._seal_guard import (
        CapsuleSealInvalidError,
        CapsuleSealRequiredError,
    )
    from novafabric.evidence.bundle import CapsuleChangedError, UnsafeSkipsError

    if isinstance(exc, CapsuleSealRequiredError):
        return 409, "no .seal and a seal was required", exc.capsule_dir.name
    if isinstance(exc, CapsuleSealInvalidError):
        reason = f"seal verification failed (reason: {exc.reason})"
        return 409, reason, exc.capsule_dir.name
    if isinstance(exc, UnsafeSkipsError):
        return 409, "a capsule in the cart records unsafe_skips", None
    if isinstance(exc, CapsuleChangedError):
        return 409, "a capsule in the cart changed while it was being exported", None
    return (
        422,
        "a capsule in the cart is incomplete or malformed, or two share a run id",
        None,
    )


@dataclass(frozen=True)
class _Selection:
    """The cart as it stood at one read point."""

    cart_id: str
    read_point: str
    resolved: ResolvedCart
    #: Distinct capsule directories, in cart order.
    dirs: list[Path]
    #: Per directory: the first reference that named it, and its Merkle root.
    refs: dict[Path, str]
    roots: dict[Path, str]

    @property
    def unresolved(self) -> list[dict[str, Any]]:
        return [item.as_dict() for item in self.resolved.unresolved]

    @property
    def digests(self) -> dict[tuple[str, str], str | None]:
        return {(i.kind, i.ref): i.digest for i in self.resolved.items}


def _changes(
    expect: CartExpect, digests: Mapping[tuple[str, str], str | None], *, have_key: bool
) -> list[str]:
    """What differs from the preview, one line each; empty when nothing does."""
    was = {(i.kind, i.ref): i.digest for i in expect.items}
    changed = []
    for identity in [*was, *(i for i in digests if i not in was)]:
        name = " ".join(identity)
        if identity not in digests:
            changed.append(f"{name}: in the preview, not in this export")
        elif identity not in was:
            changed.append(f"{name}: not in the preview")
        elif was[identity] != digests[identity]:
            if digests[identity] is None:
                changed.append(f"{name}: can no longer be read")
            elif was[identity] is None:
                changed.append(f"{name}: can be read now")
            else:
                changed.append(f"{name}: its files changed")
    if have_key and expect.signing_key_id is None:
        changed.append("the signing key: the server has one now")
    elif not have_key and expect.signing_key_id is not None:
        changed.append("the signing key: the server no longer has it")
    return changed


def _preview_outdated(changed: list[str]) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "error": "preview_outdated",
            "detail": "the export is not what the preview showed; nothing was exported",
            "changed": changed,
            "remedy": "preview the cart again, then export it",
        },
    )


def _check_size(dirs: list[Path]) -> None:
    total_bytes = sum(_dir_bytes(d) for d in dirs)
    if total_bytes > MAX_CART_CAPSULE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"the cart's capsules total {total_bytes} bytes; one dashboard "
                f"export is bounded at {MAX_CART_CAPSULE_BYTES} bytes. Split the "
                "cart, or export from the CLI."
            ),
        )


def _load_signer(key_path: Path) -> LocalSigner:
    from novafabric.evidence.signing import LocalSigner

    try:
        return LocalSigner(key_path)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=500,
            detail=client_error_text(exc, where="loading the signing key"),
        ) from exc


def build_evidence_cart_router(
    verify_token: Callable[..., Any],
    *,
    capsule_dir: Path,
    resolve_capsule: Callable[[str, Path], Path],
    server_token_fp: str,
    audit_append: Callable[..., dict[str, Any]],
    hold_locations: HoldLocations | None = None,
) -> APIRouter:
    """Build the cart-export router.

    ``resolve_capsule`` is serve's own run-id → directory resolver (404 on an
    unknown id), injected so this module never imports ``serve.app``.
    ``server_token_fp`` lets the record say ``shared-token`` for the one shared
    credential and ``credential`` for an issued one (ADR-0231 D3) without this
    module seeing any token. ``audit_append`` is ``serve.audit.append``.
    ``hold_locations`` is where serve looks for holds beside the capsule store.
    """
    router = APIRouter(tags=["evidence-cart"])
    single_flight = asyncio.Lock()

    def _identity(actor_fp: str) -> tuple[str, str]:
        source = "shared-token" if actor_fp == server_token_fp else "credential"
        label = f"dashboard:{actor_fp}"
        return label, source

    def _resolve(body: CartSelection, actor_label: str) -> _Selection:
        """Read every reference once. Raises 422 when a capsule may not be exported at all."""
        from novafabric.evidence.cart import (
            CartItem,
            CartItemKind,
            EvidenceCart,
            capsule_holds,
        )

        cart = EvidenceCart(owner=actor_label)
        for raw in body.items:
            try:
                kind = CartItemKind(raw.kind)
            except ValueError as exc:
                allowed = ", ".join(k.value for k in CartItemKind)
                raise HTTPException(
                    status_code=422,
                    detail=f"unknown cart item kind {raw.kind!r}; allowed: {allowed}",
                ) from exc
            cart.add(
                CartItem(
                    kind=kind,
                    ref=raw.ref,
                    # The cart lives in the browser (D7); who added an item is
                    # the client's claim. The authenticated exporter is recorded
                    # separately as ``assembled_by``.
                    added_by=raw.added_by or actor_label,
                    added_at=raw.added_at,
                    added_from=raw.added_from,
                    note=raw.note,
                )
            )

        dirs: dict[tuple[str, str], Path] = {}
        #: Why each refused capsule was refused: a link or special file inside
        #: it (the Merkle root never follows one), or a 403 from resolution (a
        #: top-level link, a root linked out of the read roots). Not
        #: "unresolved": the reference names a capsule that no export may carry,
        #: so ``accept_unresolved`` must not turn it into a recorded omission.
        refused: list[str] = []

        def _digest_for(item: CartItem) -> str | None:
            from novafabric.evidence.merkle import capsule_merkle_root

            if item.kind.value not in RESOLVABLE_KINDS:
                raise _NotResolvable(
                    f"'{item.kind.value}' items have no resolver yet; only run and "
                    "capsule references are exported in this release (planned)"
                )
            try:
                cdir = resolve_capsule(item.ref, capsule_dir)
            except HTTPException as exc:
                if exc.status_code == 403:
                    refused.append(f"{item.ref}: {exc.detail}")
                raise LookupError(str(exc.detail)) from exc
            try:
                digest = capsule_merkle_root(cdir)
            except CapsuleEntryError as exc:
                refused.append(f"{item.ref}: {_refusal_reason(exc)}")
                raise
            dirs[item.identity()] = cdir
            return digest

        def _holds_for(item: CartItem) -> tuple[str, ...]:
            # Holds are registry-global (``<capsule base>/../registries/*``), so
            # the lookup takes serve's capsule *base* — the same directory the
            # holds router writes under and the delete route reads — not the
            # per-run directory, whose parent would name no registry at all.
            if item.identity() not in dirs:
                return ()
            return capsule_holds(capsule_dir, locations=hold_locations)

        read_point = datetime.now(timezone.utc).isoformat()
        resolved = cart.resolve(
            resolved_at=read_point,
            resolved_by=actor_label,
            digest_for=_digest_for,
            holds_for=_holds_for,
        )
        if refused:
            # The builder refuses such a capsule too (422); refusing here keeps
            # a linked capsule from becoming a recorded "omission" in a bundle.
            raise HTTPException(status_code=422, detail=_refusal_detail(refused))
        # Two references (a run id and a capsule id) can name one directory;
        # the builder refuses a repeated subject, so collapse here and say so.
        unique: list[Path] = []
        seen: set[Path] = set()
        refs: dict[Path, str] = {}
        roots: dict[Path, str] = {}
        for item in resolved.items:
            found = dirs.get((item.kind, item.ref))
            if item.digest is None or found is None:
                continue
            real = found.resolve()
            if real not in seen:
                seen.add(real)
                # Keyed as the builder names it: a held directory keeps the path it was
                # held by, which is not the real one when that path goes through a link.
                key = resolve_capsule_root(found, operation="evidence cart")
                unique.append(found)
                refs[key] = item.ref
                roots[key] = item.digest
        cart_id = body.cart_id or hashlib.sha256(
            json.dumps(
                [list(i.identity()) for i in cart.items], separators=(",", ":")
            ).encode()
        ).hexdigest()[:16]
        return _Selection(cart_id, read_point, resolved, unique, refs, roots)

    def _preview(body: CartSelection, actor_fp: str) -> CartPreviewResponse:
        from novafabric.capsule._manifest_write import check_export_directory
        from novafabric.evidence.bundle import (
            PREDICATE_BUNDLE_MEMBERS,
            CapsulePlan,
            plan_capsule_set,
        )
        from novafabric.evidence.signing import public_key_path_for

        actor_label, _source = _identity(actor_fp)
        sel = _resolve(body, actor_label)
        _check_size(sel.dirs)
        out_dir, key_path = _nf_paths.evidence_dir(), _default_key_path()
        check_export_directory(out_dir)

        creates = []
        if key_path.exists():
            key_id = _load_signer(key_path).keyid
        else:
            check_export_directory(key_path.parent)
            key_id = None
            creates = [
                CartPlannedFile(path=str(key_path), what="a new private signing key, kept"),
                CartPlannedFile(
                    path=str(public_key_path_for(key_path)), what="its public key"
                ),
            ]
        creates.append(
            CartPlannedFile(
                path=str(out_dir / f"cart-{sel.cart_id}-<UTC time of the export>.zip"),
                what="the signed Evidence Bundle",
            )
        )

        capsules = []
        plans = plan_capsule_set(sel.dirs, require_seal=body.require_seal) if sel.dirs else {}
        for path, plan in plans.items():
            if isinstance(plan, CapsulePlan):
                capsules.append(
                    CartPlannedCapsule(
                        ref=sel.refs[path],
                        run_id=plan.run_id,
                        capsule_hash=plan.capsule_hash,
                        statements=list(plan.statements),
                        left_out=list(plan.left_out),
                    )
                )
                continue
            problem = client_error_text(
                plan, where="evidence cart preview", message=_capsule_refusal(plan)[1]
            )
            capsules.append(CartPlannedCapsule(ref=sel.refs[path], problem=problem))

        unresolved = sel.unresolved
        held = sorted({hold for item in sel.resolved.items for hold in item.legal_holds})
        return CartPreviewResponse(
            exportable=(
                bool(capsules)
                and not any(c.problem for c in capsules)
                and (body.accept_unresolved or not unresolved)
            ),
            signing_key=CartSigningKey(
                action="create" if key_id is None else "use",
                key_id=key_id,
                path=str(key_path),
                public_key_path=str(public_key_path_for(key_path)),
            ),
            creates=creates,
            appends_to=[
                CartPlannedFile(path=str(_audit_log_path()), what="the hash-chained audit log"),
                CartPlannedFile(
                    path=str(_nf_paths.dashboard_audit_path()), what="the dashboard audit log"
                ),
            ],
            capsules=capsules,
            bundle_statements=[PREDICATE_BUNDLE_MEMBERS],
            unresolved=unresolved,
            contains_held_evidence=bool(held),
            legal_holds=held,
            legal_hold_status_unknown_count=len(sel.resolved.hold_status_unknown),
            not_checked=[
                "the export policy: it is evaluated, and its decision recorded, at the export"
            ],
            expect=CartExpect(
                signing_key_id=key_id,
                items=[
                    CartExpectedItem(kind=kind, ref=ref, digest=digest)
                    for (kind, ref), digest in sel.digests.items()
                ],
            ),
        )

    def _export(body: CartExportRequest, actor_fp: str) -> dict[str, Any] | JSONResponse:
        from novafabric.audit import AuditEventType, AuditLog
        from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
        from novafabric.evidence.bundle import (
            CapsuleSetBundleBuilder,
            CapsuleValidationError,
            PolicyAuditUnavailableError,
            UnsafeSkipsError,
        )
        from novafabric.evidence.cart import CURATION_DISCLOSURE
        from novafabric.evidence.workspace import export_workspace
        from novafabric.policy import PolicyDeniedError
        from novafabric.policy._denial import public_denial

        actor_label, identity_source = _identity(actor_fp)
        sel = _resolve(body, actor_label)
        resolved, cart_id, read_point = sel.resolved, sel.cart_id, sel.read_point
        key_path = _default_key_path()
        if body.expect is not None:
            changed = _changes(body.expect, sel.digests, have_key=key_path.exists())
            if changed:
                return _preview_outdated(changed)
        unresolved = sel.unresolved
        if unresolved and not body.accept_unresolved:
            return JSONResponse(
                status_code=409,
                content={
                    "error": "unresolved_items",
                    "unresolved": unresolved,
                    "remedy": (
                        "remove the listed items from the cart, or export with "
                        "accept_unresolved=true to record them as omissions in "
                        "the bundle's curation record"
                    ),
                },
            )
        if not sel.dirs:
            raise HTTPException(
                status_code=422,
                detail=(
                    "the cart resolves to no capsule; there is nothing to export. "
                    "Add at least one run or capsule reference."
                ),
            )
        _check_size(sel.dirs)

        contains_held = any(item.legal_holds for item in resolved.items)
        assembly_by = {"id": actor_label, "identity_source": identity_source}
        curation: dict[str, Any] = {
            **resolved.as_dict(),
            # Spec §2.2 manifest additions, carried in the hashed curation file.
            "assembly": {
                "method": "operator-curated",
                "cart_id": cart_id,
                "assembled_by": [assembly_by],
                "item_provenance": [
                    {
                        "kind": i.kind,
                        "ref": i.ref,
                        "added_at": i.added_at,
                        "added_by": i.added_by,
                        **({"added_from": i.added_from} if i.added_from else {}),
                    }
                    for i in resolved.items
                ],
            },
            "completeness": {"claim": "curated", "statement": CURATION_DISCLOSURE},
            "contains_held_evidence": contains_held,
        }

        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        check_export_directory(_nf_paths.evidence_dir())
        try:
            key_autogenerated = _ensure_signing_key(key_path)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=500,
                detail=client_error_text(exc, where="loading the signing key"),
            ) from exc
        signer = _load_signer(key_path)
        if body.expect is not None and (
            not key_autogenerated
            if body.expect.signing_key_id is None
            else body.expect.signing_key_id != signer.keyid
        ):
            return _preview_outdated(["the signing key: it is not the one the preview named"])

        out_dir = _nf_paths.evidence_dir()
        with export_workspace(out_dir) as work:
            final_path = _free_bundle_path(
                out_dir, f"cart-{cart_id}-{read_point[:19].replace(':', '')}"
            )
            partial = work / final_path.name
            cli_verify = nova_command("nova verify", final_path)
            refs = [{"kind": i.kind, "ref": i.ref} for i in resolved.items]

            def _record_failure(error: str) -> None:
                audit_append(
                    action="evidence_cart_export",
                    args={"cart_id": cart_id, "items": refs},
                    cli_equivalent=cli_verify,
                    actor_token_fp=actor_fp,
                    result="error",
                    error=error,
                    identity_source=identity_source,
                    actor_id=actor_label,
                    required_scope="admin",
                )

            try:
                CapsuleSetBundleBuilder(
                    sel.dirs,
                    signer,
                    partial,
                    actor=actor_label,
                    curation=curation,
                    require_seal=body.require_seal,
                    expected_roots=sel.roots,
                    workspace=work,
                ).build()
            except PolicyDeniedError as exc:
                partial.unlink(missing_ok=True)
                _record_failure(f"policy denied: {exc}")
                detail = client_error_text(
                    exc,
                    where="evidence cart export",
                    message=(
                        f"policy denied export {public_denial(exc.reason)}; nothing was exported"
                    ),
                )
                raise HTTPException(status_code=403, detail=detail) from exc
            except (CapsuleSealInvalidError, UnsafeSkipsError, CapsuleValidationError) as exc:
                partial.unlink(missing_ok=True)
                status, reason, name = _capsule_refusal(exc)
                detail = client_error_text(
                    exc,
                    where="evidence cart export",
                    run_id=name,
                    message=f"{reason}; nothing was exported",
                )
                _record_failure(detail if isinstance(exc, CapsuleSealInvalidError) else str(exc))
                raise HTTPException(status_code=status, detail=detail) from exc
            except PolicyAuditUnavailableError as exc:
                # The builder's policy decision rides the same chained audit log; if
                # it cannot be recorded, nothing was built and nothing is exported.
                partial.unlink(missing_ok=True)
                logger.error("evidence cart export refused: %s", exc)
                _record_failure("audit append failed: policy decision")
                return _audit_unavailable()
            except Exception as exc:
                # A full disk, a file that went unreadable: the attempt is still on record.
                partial.unlink(missing_ok=True)
                try:
                    _record_failure(type(exc).__name__)
                except Exception:  # noqa: BLE001 — the first failure is the one to report
                    logger.exception("the failed evidence cart export could not be recorded")
                raise

            bundle_sha = _sha256_file(partial)
            size = partial.stat().st_size
            details = {
                "cart_id": cart_id,
                "bundle_sha256": bundle_sha,
                "bundle_path": str(final_path),
                "size_bytes": size,
                "items": refs,
                "unresolved_count": len(unresolved),
                "contains_held_evidence": contains_held,
                "legal_holds": curation["legal_holds_present"],
                "legal_hold_status_unknown_count": len(resolved.hold_status_unknown),
                "identity_source": identity_source,
                "read_point": read_point,
                "adr": "ADR-0239",
            }
            try:
                entry = AuditLog(_audit_log_path()).append(
                    event_type=AuditEventType.EVIDENCE_EXPORT,
                    actor=actor_label,
                    resource_id=f"sha256:{bundle_sha}",
                    details=details,
                )
            except Exception as exc:  # noqa: BLE001 — no audit, no export
                partial.unlink(missing_ok=True)
                logger.error("evidence cart export refused: chained audit append failed: %s", exc)
                _record_failure(f"audit append failed: {type(exc).__name__}")
                return _audit_unavailable()
            fsync_file(partial)
            os.replace(partial, final_path)
            fsync_dir(final_path.parent)

        extra: dict[str, Any] = {
            "bundle_sha256": bundle_sha,
            "size_bytes": size,
            "audit_entry_hash": entry.entry_hash,
            "contains_held_evidence": contains_held,
        }
        if key_autogenerated:
            extra["key_autogenerated_at"] = str(key_path)
        audit_append(
            action="evidence_cart_export",
            args={"cart_id": cart_id, "items": refs},
            cli_equivalent=cli_verify,
            actor_token_fp=actor_fp,
            extra=extra,
            identity_source=identity_source,
            actor_id=actor_label,
            resource=f"sha256:{bundle_sha}",
            required_scope="admin",
        )
        return {
            "ok": True,
            "bundle_path": str(final_path),
            "bundle_sha256": bundle_sha,
            "size_bytes": size,
            "item_count": len(resolved.items),
            "capsule_count": len(sel.dirs),
            "unresolved": unresolved,
            "contains_held_evidence": contains_held,
            "legal_holds": curation["legal_holds_present"],
            "legal_hold_status_unknown_count": len(resolved.hold_status_unknown),
            "audit_entry_hash": entry.entry_hash,
            "key_autogenerated": key_autogenerated,
            "cli_verify": cli_verify,
        }

    async def _alone(work: Callable[[Any, str], Any], body: CartSelection, actor_fp: str) -> Any:
        """Run *work* on a cart within bounds, one at a time per server."""
        if not body.items:
            raise HTTPException(status_code=422, detail="the cart is empty")
        if len(body.items) > MAX_CART_ITEMS:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"{len(body.items)} items; one export is bounded at "
                    f"{MAX_CART_ITEMS} items. Split the cart."
                ),
            )
        if single_flight.locked():
            raise HTTPException(
                status_code=429,
                detail="another evidence-cart export or preview is running; retry when it finishes",
            )
        async with single_flight:
            return await asyncio.to_thread(work, body, actor_fp)

    @router.post(
        "/api/evidence/cart/preview",
        operation_id="dashboardPreviewEvidenceCart",
        responses={200: {"model": CartPreviewResponse}},
        response_model=None,
    )
    async def preview_cart(
        body: CartSelection = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> Any:
        """What an export of this cart would sign, with which key, and which files it
        would create. Writes nothing. Experimental."""
        return await _alone(_preview, body, actor_fp)

    def _about_refused(call: Call) -> tuple[dict[str, Any], str]:
        body: CartExportRequest = call["body"]
        args: dict[str, Any] = {"cart_id": body.cart_id} if body.cart_id else {}
        if len(body.items) > MAX_CART_ITEMS:
            return {**args, "item_count": len(body.items)}, ""
        return {**args, "items": [{"kind": i.kind, "ref": i.ref} for i in body.items]}, ""

    def _identity_of_refused(call: Call, actor_fp: str) -> dict[str, Any]:
        label, source = _identity(actor_fp)
        return {"identity_source": source, "actor_id": label, "required_scope": "admin"}

    def _reason_of_refused(status: int, reason: str) -> str:
        kind = "unknown cart item kind"  # its text quotes the kind sent
        return kind if reason.startswith(kind) else reason

    @router.post(
        "/api/evidence/cart/export",
        operation_id="dashboardExportEvidenceCart",
        responses={200: {"model": CartExportResponse}},
        response_model=None,
    )
    @refusal_recorder(verify_token)(
        "evidence_cart_export",
        _about_refused,
        confirmed=True,
        say=_reason_of_refused,
        about=_identity_of_refused,
    )
    async def export_cart(
        body: CartExportRequest = Body(...),
        actor_fp: str = Depends(verify_token),
    ) -> Any:
        """Export the session cart as one signed Evidence Bundle (ADR-0239). Experimental."""
        if not body.confirmed:
            raise HTTPException(
                status_code=400, detail="confirmation required (set confirmed=true)"
            )
        return await _alone(_export, body, actor_fp)

    return router
