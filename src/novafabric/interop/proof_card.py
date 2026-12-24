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

"""A shareable summary of one offline capsule verification (experimental).

:func:`build_proof_card` verifies a capsule with the same function ``nova verify``
uses and records what that run established; :func:`render_markdown` writes it for
a tracker that renders Markdown, such as an MLflow run artifact.

The card is meant to leave the machine, so it is built from an allowlist: fixed
wording, a validated run id and capture mode, and two digests. No path, file name,
certificate subject, verification error text or capsule content is copied.

The card is unsigned text. It is a pointer to the verify command, not evidence.
"""

from __future__ import annotations

import html
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest
from novafabric._oneline import one_line
from novafabric.evidence.merkle import capsule_root
from novafabric.trust.novaseal import (
    LOG_INCLUSION_LOCAL,
    LOG_INCLUSION_NOT_CHECKED,
    LOG_INCLUSION_PROOF,
)
from novafabric.trust.novaseal.capsule_verify import CapsuleVerification, verify_capsule
from novafabric.trust.novaseal.identity_trust import IDENTITY_TRUST_STATEMENTS

SCHEMA_VERSION: Literal["0.1.0"] = "0.1.0"

Verdict = Literal["verified", "failed", "unverified"]
CheckState = Literal["passed", "failed", "unverified"]

#: The same files the MLflow back-link leaves out of its digest, so the two agree.
_ANNOTATION_FILES = frozenset({"scores.jsonl", "comments.jsonl"})
# No path separator, dot or colon: an id cannot carry a path, host or URL.
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST_RE = re.compile(r"(sha256:)?[0-9a-f]{64}")
#: ``capture_mode`` values of the Run Capsule schema, and what each says about origin.
_ORIGINS: dict[str, str] = {
    "cli-wrapper": "captured by NovaFabric",
    "sdk-decorator": "captured by NovaFabric",
    "otel-import": "imported from OpenTelemetry spans",
    "manual": "assembled by hand or from a report",
}
_UNKNOWN_ORIGIN = "unknown"

_LIMITS: tuple[str, ...] = (
    "A seal does not show that every event of the run was recorded.",
    "A seal does not show that the recorded content is true or that the run was correct.",
    "Nothing about a tracking server, its run or its tags was checked.",
    "This card is unsigned text and can be edited. Run the command below on your own copy "
    "of the capsule.",
)


class ProofCardError(Exception):
    """A card cannot be built: there is no capsule, or the seal config cannot load."""


class ProofCheck(BaseModel):
    """One check and what it established."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    state: CheckState
    detail: str


class ProofCard(BaseModel):
    """What one offline verification of one capsule established."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["0.1.0"] = SCHEMA_VERSION
    verdict: Verdict
    run_id: str | None
    capsule_digest: str | None
    origin: str
    checks: tuple[ProofCheck, ...]
    limits: tuple[str, ...]
    verify_command: str
    generated_at: str


def _checks(report: CapsuleVerification) -> list[ProofCheck]:
    result, binding = report.result, report.binding
    out: list[ProofCheck] = []

    def add(name: str, state: CheckState, detail: str) -> None:
        out.append(ProofCheck(name=name, state=state, detail=detail))

    if result.signature_ok and result.certificate_bound:
        add("Signature", "passed", "the DSSE signature verifies")
    else:
        add("Signature", "failed", "the DSSE signature does not verify")

    if not binding.ok or not report.capsule_id_ok:
        add("Files as sealed", "failed", "the directory disagrees with what was signed")
    elif not binding.digests_present:
        add("Files as sealed", "unverified", "the seal names no evidence files")
    elif binding.unlisted:
        add(
            "Files as sealed",
            "passed",
            f"the files the seal names are unchanged; {len(binding.unlisted)} other "
            "file(s) are not covered by it",
        )
    else:
        add("Files as sealed", "passed", "the files the seal names are unchanged")

    level = result.identity_trust
    anchored = report.chain_check is not None and report.chain_check.ok
    if not report.chain_ok:
        add("Signer identity", "failed", "the signer does not chain to the CA bundle used")
    else:
        add(
            "Signer identity",
            "passed" if anchored else "unverified",
            IDENTITY_TRUST_STATEMENTS.get(level, IDENTITY_TRUST_STATEMENTS["none"]),
        )

    if result.timestamp_ok is False or not report.tsa_ok:
        add("Timestamp", "failed", "the RFC 3161 token or its TSA chain does not verify")
    elif result.timestamp_ok is None:
        add("Timestamp", "unverified", "no RFC 3161 token; there is no trusted time")
    elif result.timestamp_trust == "anchored":
        add("Timestamp", "passed", "the token chains to a TSA anchor used for this check")
    else:
        add("Timestamp", "unverified", "a token is present but no TSA anchor was used")

    if not result.log_integrity_ok and result.log_inclusion != LOG_INCLUSION_NOT_CHECKED:
        add("Transparency log", "failed", "Merkle log inclusion does not verify")
    elif result.log_inclusion == LOG_INCLUSION_LOCAL:
        add("Transparency log", "passed", "the entry is in the Merkle log on the checking host")
    elif result.log_inclusion == LOG_INCLUSION_PROOF:
        add(
            "Transparency log",
            "unverified",
            "only the inclusion proof carried in the capsule was checked",
        )
    else:
        add("Transparency log", "unverified", "Merkle log inclusion was not checked")

    if report.capture_incomplete:
        add("Capture", "failed", "the capture stopped before it finished")
    if report.capture_tampered is not None:
        add("Capture", "failed", "the capture recorded tampering by its workload")
    if report.special_entries:
        add("Capsule directory", "failed", "it holds links or special files")
    if report.errors:
        add("Seal files", "failed", "a seal file could not be read safely")
    return out


def _digest_of(capsule_dir: Path) -> str | None:
    try:
        return capsule_root(capsule_dir, exclude=lambda p: p.name in _ANNOTATION_FILES)
    except (OSError, CapsuleEntryError, ValueError):
        return None


def build_proof_card(
    capsule_dir: str | Path,
    *,
    ca_bundle: str | Path | None = None,
    tsa_ca_bundle: str | Path | None = None,
) -> ProofCard:
    """Verify *capsule_dir* offline and describe what was established.

    A capsule that is not sealed is ``unverified``; a seal that fails, or was
    removed, is ``failed``. Like ``nova verify``, this host's ``novaseal.yaml``
    is used when there is one.

    Raises:
        ProofCardError: *capsule_dir* is not a capsule, or the seal config is unusable.
    """
    from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415
    from novafabric.trust.novaseal.config import (  # noqa: PLC0415
        SealConfigError,
        load_signing_profile,
    )

    directory = Path(capsule_dir)
    if not directory.is_dir():
        raise ProofCardError("not a capsule directory")
    try:
        profile = load_signing_profile()
    except SealConfigError as exc:
        raise ProofCardError(f"the NovaSeal config cannot be used: {exc}") from exc

    # A link, a file or an unreadable entry counts: `nova verify` fails it too.
    sealed = os.path.lexists(directory / ".seal")
    try:
        manifest = read_capsule_manifest(directory, operation="proof card")
    except CapsuleManifestError:
        manifest = None
        if not sealed:
            raise ProofCardError("the capsule manifest cannot be read") from None
    if manifest is None and not sealed:
        raise ProofCardError("not a capsule: no manifest and no seal")

    verdict: Verdict
    checks: list[ProofCheck]
    # Anchors that took part, given here or configured in novaseal.yaml: the reader
    # needs the same ones to reproduce the result.
    used_ca, used_tsa = ca_bundle is not None, tsa_ca_bundle is not None
    try:
        if sealed:
            report = verify_capsule(
                directory,
                profile,
                ca_bundle=None if ca_bundle is None else Path(ca_bundle),
                tsa_ca_bundle=None if tsa_ca_bundle is None else Path(tsa_ca_bundle),
            )
            verdict = "verified" if report.valid else "failed"
            checks = _checks(report)
            used_ca = used_ca or report.chain_check is not None
            used_tsa = used_tsa or report.tsa_check is not None
        elif seal_verdict_for_reading(directory).coverage == "invalid":
            verdict = "failed"
            checks = [
                ProofCheck(
                    name="Seal", state="failed", detail="a seal was removed without explanation"
                )
            ]
        else:
            verdict = "unverified"
            checks = [
                ProofCheck(
                    name="Seal",
                    state="unverified",
                    detail="the capsule has no seal, so nothing was cryptographically checked",
                )
            ]
    except Exception:  # noqa: BLE001 — a check that could not run is never a pass
        verdict = "unverified"
        checks = [
            ProofCheck(name="Seal", state="unverified", detail="verification could not be run")
        ]

    data = manifest.data if manifest is not None else {}
    run_id = data.get("run_id")
    mode = data.get("capture_mode")
    command = ["nova", "verify"]
    if used_ca:
        command += ["--ca-bundle", "<ca-bundle>"]
    if used_tsa:
        command += ["--tsa-ca-bundle", "<tsa-ca-bundle>"]
    command.append("<capsule-directory>")
    return ProofCard(
        verdict=verdict,
        run_id=run_id if isinstance(run_id, str) and _ID_RE.fullmatch(run_id) else None,
        # No fresh digest for bytes the seal contradicts: it would read as their identity.
        capsule_digest=None if verdict == "failed" else _digest_of(directory),
        origin=_ORIGINS.get(mode, _UNKNOWN_ORIGIN) if isinstance(mode, str) else _UNKNOWN_ORIGIN,
        checks=tuple(checks),
        limits=_LIMITS,
        verify_command=" ".join(command),
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|~])")


def _md(value: str) -> str:
    """*value* as inert inline Markdown: one line, no HTML, links, emphasis or cells."""
    escaped = _MARKDOWN_SPECIAL.sub(r"\\\1", one_line(value, limit=400))
    return html.escape(escaped, quote=False)


def _headline(card: ProofCard) -> str:
    if card.verdict == "failed":
        return "Verification: FAILED"
    if card.verdict == "unverified":
        return "Verification: UNVERIFIED"
    if any(c.name == "Signer identity" and c.state != "passed" for c in card.checks):
        return "Verification: seal checks passed, signer identity UNVERIFIED"
    return "Verification: seal checks passed"


def render_markdown(card: ProofCard) -> str:
    """*card* as Markdown. Every value is escaped, so an edited card model stays inert."""
    # A claim read from a capsule that did not verify is labelled as only a claim.
    claim = "" if card.verdict == "verified" else " (unverified claim of the capsule)"
    digest = card.capsule_digest
    if digest is None or not _DIGEST_RE.fullmatch(digest):
        digest = "not available"
    lines = [
        f"## {_md(_headline(card))}",
        "",
        f"- Run id: {_md(card.run_id or 'not available')}{_md(claim)}",
        f"- Capture origin, as the capsule records it: {_md(card.origin)}{_md(claim)}",
        f"- Capsule digest: {digest}",
        f"- Checked at: {_md(card.generated_at)} (the clock of the checking host)",
        "",
        "| Check | Result | Detail |",
        "|---|---|---|",
        *(
            f"| {_md(c.name)} | {_md(c.state.upper())} | {_md(c.detail)} |"
            for c in card.checks
        ),
        "",
        "### Limits",
        "",
        *(f"- {_md(limit)}" for limit in card.limits),
        "",
        "### Verify it yourself (offline)",
        "",
        # Indented code, not a fence: nothing inside can close it.
        f"    {one_line(card.verify_command, limit=200)}",
        "",
    ]
    return "\n".join(lines)
