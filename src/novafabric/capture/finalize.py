"""The one capsule finalization path, shared by every capsule writer.

Everything from "the workload's files are written" to "sealed" lives here:

1. :func:`write_redacted_manifest` -- the manifest is redacted as a data structure
   (built-in rules, then ADR-0135 maskers, then the built-in rules again) before
   ``capsule.yaml`` is first written (ADR-0009).
2. :func:`finalize_capsule` -- ``lineage.jsonl`` is written and indexed
   (best-effort, ADR-0251 §6), scanned late, the ADR-0009 residual pass rescans
   the whole capsule, ``redaction-proof.json`` is written once,
   ``evidence_digests`` binds every file (ADR-0251), the final manifest is gated
   (fail closed: a hit leaves the capsule unsealed), and the capsule is sealed
   when a signing profile exists (opt-in, ADR-0301).

``nova capture`` (:class:`~novafabric.capture.orchestrator.CaptureOrchestrator`)
calls the two steps around its own C2PA marker and PII gate, with the strict
semantics it always had. Framework adapters and the ``@agent`` decorator call
:func:`finalize_in_process_capsule`, which runs the main scan and both steps and
**never raises**: the wrapped call's result or exception belongs to the user, so a
finalization failure degrades to an unsealed capsule whose
``metadata.finalization_error`` says why.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml, _fast_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    find_capsule_special_entries,
    is_capsule_regular_file,
    make_capsule_dir,
    open_capsule_file,
    read_required_capsule_member,
    replace_capsule_file,
)
from novafabric._capsule_incomplete import (
    CAPTURE_INCOMPLETE_KEY,
    CAPTURE_INCOMPLETE_NOTE,
    HEALTH_UNWRITTEN_KEY,
    holds_unredacted_streams,
    incomplete_capsule_kind,
    unfinished_call,
)
from novafabric._command_line import nova_command
from novafabric._paths import nova_home, unwritable_home_hint
from novafabric.capture import _run_lock
from novafabric.capture.event_recorder import suppressed_capture
from novafabric.capture.secrets import (
    ResidualSecretError,
    SecretScannerV0,
    mask_named_values,
    merge_scan_results,
    recompute_chain_hash,
    redact_secrets_in_text,
    scan_text_rule_ids,
)
from novafabric.capture.tamper import record_planted_entries_in_manifest

logger = logging.getLogger(__name__)

#: The ``metadata`` key an in-process capsule uses to say why it is not sealed.
FINALIZATION_ERROR_KEY = "finalization_error"

#: ``capsule.yaml`` carries ``metadata.capture_incomplete`` from its first write
#: (:func:`write_redacted_manifest`) until :func:`finalize_capsule` (or
#: :func:`_record_unsealed`) writes the final manifest; see
#: :mod:`novafabric._capsule_incomplete`, which every reader uses.


def _marked_incomplete(manifest: dict[str, Any]) -> dict[str, Any]:
    """A copy of *manifest* carrying the in-progress marker (the input is not mutated)."""
    metadata = manifest.get("metadata")
    merged = {**(metadata if isinstance(metadata, dict) else {})}
    merged[CAPTURE_INCOMPLETE_KEY] = CAPTURE_INCOMPLETE_NOTE
    return {**manifest, "metadata": merged}


@dataclass(frozen=True)
class FinalizeResult:
    """What finalization did.

    ``unsealed_reason`` is set only when the capsule *could* have been sealed and
    was not: the manifest gate refused it, the seal itself failed, or (in-process
    only) finalization raised. A capsule with no signing profile is unsealed by
    design (ADR-0301) and has no reason.
    """

    manifest: dict[str, Any]
    sealed: bool
    unsealed_reason: str | None = None
    #: The ``replayability.json`` document written into the capsule (what a strict
    #: mocked replay would do with it); ``None`` when it could not be computed.
    replayability: dict[str, Any] | None = None


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def settle_masked_media(
    capsule_dir: Path, scanner: SecretScannerV0, proof: dict[str, Any]
) -> dict[str, Any]:
    """Make media references agree with the blobs the scan and the maskers changed.

    A rewritten blob is scanned once more first (masking one of two keys written
    together can uncover the other), so the name it takes is of its final bytes.
    Fail-open: a failure is logged and leaves a mismatch ``nova validate`` reports.
    Returns the proof, with that second scan and the blobs' new names folded in, so
    its hashes are of the files as they are left.
    """
    from novafabric.capture.media import (  # noqa: PLC0415
        iter_media_parts,
        masked_media_refs,
        reconcile_masked_media,
    )

    def refs() -> list[Any]:
        return [media.get("blob_ref") for _, media in iter_media_parts(capsule_dir)]

    try:
        for ref in masked_media_refs(capsule_dir, proof):
            targets, findings, _removed = scanner.scan_and_redact_refs(
                [(ref, "output-artifact")]
            )
            for target in targets:
                proof = scanner.fold_rescan(proof, target, findings)
        before = refs()
        if reconcile_masked_media(capsule_dir, proof):
            # The same parts in the same order: only what each one names changed.
            proof = _record_moved_blobs(capsule_dir, proof, zip(before, refs()))
    except Exception as exc:  # noqa: BLE001 -- never fails the capture
        logger.warning(
            "novafabric: media references not updated after masking (%s)",
            type(exc).__name__,
        )
    return proof


def _record_moved_blobs(
    capsule_dir: Path,
    proof: dict[str, Any],
    pairs: Iterable[tuple[Any, Any]],
) -> dict[str, Any]:
    """Record in *proof* what became of each blob a reference moved off.

    *pairs* is ``(old, new)`` of every media reference, ``new`` None for a blob that
    was dropped. The old name's target records a removed file and the new name gets
    a target of its own, which keeps the digest of the bytes before redaction: a
    later `nova redact` accounts for a file that could not be listed by it.
    """
    targets = [dict(target) for target in proof.get("targets", [])]
    by_ref = {target["ref"]: target for target in targets}
    # A name that is no string names no file, and cannot be a key.
    for old, new in dict.fromkeys(pair for pair in pairs if isinstance(pair[0], str)):
        target = by_ref.get(old)
        if target is None or old == new:
            continue
        if new is not None and new not in by_ref and (made := _digest_entry(capsule_dir, new)):
            by_ref[new] = {
                **target,
                "ref": new,
                "findings_count": 0,
                "bytes_scanned": 0,
                "hash_after_redaction": made["sha256"],
            }
            targets.append(by_ref[new])
        if not os.path.lexists(capsule_dir / old):
            target["hash_after_redaction"] = "sha256:" + hashlib.sha256(b"").hexdigest()
    calls = by_ref.get("model-calls.jsonl")
    if calls and (stream := _digest_entry(capsule_dir, "model-calls.jsonl")):
        calls["hash_after_redaction"] = stream["sha256"]
    return recompute_chain_hash({**proof, "targets": targets})


def settle_redacted_media(
    capsule_dir: Path, scanner: SecretScannerV0, proof: dict[str, Any]
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """:func:`settle_masked_media` for a finished capsule, whose manifest exists.

    ``capsule.yaml`` lists each stored blob among its ``outputs``, so that list
    follows the blobs too. Returns ``(proof, new blob refs)``; the caller lists
    the new refs in ``evidence_digests`` with the other rewritten files.
    """
    from novafabric.capsule._manifest_write import write_capsule_manifest  # noqa: PLC0415
    from novafabric.capture.media import (  # noqa: PLC0415
        collect_media_artifacts,
        iter_media_parts,
    )

    def stored() -> set[str]:
        # Every name, not one per content: the same bytes can be stored twice.
        return {
            media["blob_ref"]
            for _, media in iter_media_parts(capsule_dir)
            if isinstance(media.get("blob_ref"), str)
        }

    before = stored()
    proof = settle_masked_media(capsule_dir, scanner, proof)
    after = stored()
    gone = before - after
    if not gone:
        return proof, ()
    created = tuple(sorted(after - before))
    artifacts = {a["path"]: a for a in collect_media_artifacts(capsule_dir)}
    text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="media masking"
    )
    manifest = _bounded_yaml.safe_load(text or "")
    outputs = manifest.get("outputs") if isinstance(manifest, dict) else None
    if isinstance(outputs, list):
        kept = [
            e
            for e in outputs
            if not (isinstance(e, dict) and isinstance(e.get("path"), str) and e["path"] in gone)
        ]
        # ``outputs`` lists one blob per content, as at capture.
        manifest["outputs"] = kept + [artifacts[ref] for ref in created if ref in artifacts]
        write_capsule_manifest(capsule_dir, _fast_yaml.dump(manifest))
    return proof, created


def extend_masker_results(
    proof: dict[str, Any],
    findings: list[dict[str, Any]],
    errors: list[dict[str, Any]],
) -> dict[str, Any]:
    """Append ADR-0135 masker results from a later stage to the proof and re-chain it."""
    proof = dict(proof)
    proof["masker_findings"] = list(proof.get("masker_findings", [])) + list(findings)
    proof["masker_errors"] = list(proof.get("masker_errors", [])) + list(errors)
    return recompute_chain_hash(proof)


#: Capsule-relative paths never covered by ``evidence_digests``.
#: ``.seal/`` does not exist yet at digest time, and ``capsule.yaml`` is the
#: carrier of the digest map itself — it is bound instead by comparing it to the
#: signed DSSE payload at verify time (ADR-0251 §2).
_DIGEST_EXCLUDED_TOP: frozenset[str] = frozenset({".seal", "capsule.yaml"})


def evidence_digests(capsule_dir: Path) -> dict[str, Any]:
    """Hash every evidence file in *capsule_dir* for inclusion in the manifest.

    ADR-0251: the signed manifest names its evidence files (``model_calls_ref``,
    ``trace_ref``, …) by filename and nothing else, so a signature over it proves
    only that the *names* are unchanged.  Editing a recorded token count left
    ``nova verify`` fully green.  This map puts the bytes inside the signed
    payload.

    Keys are capsule-relative POSIX paths, sorted, so the payload is stable across
    filesystems.  Entry shape matches the Evidence Bundle's ``ArtifactEntry``
    (``sha256`` in ``sha256:<hex>`` form, ``size_bytes``) so the two tamper-evidence
    layers read alike.

    Every file is opened without following a link and never blocks on a FIFO
    (:func:`novafabric._capsule_fs.open_capsule_file`): a link or special file is
    not capsule content, so it is left out, never hashed through, and
    :func:`finalize_capsule` records it as tampering in the manifest.
    """
    digests: dict[str, Any] = {}
    for path in sorted(capsule_dir.rglob("*")):
        rel = path.relative_to(capsule_dir)
        if rel.parts[0] in _DIGEST_EXCLUDED_TOP:
            continue
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
        except FileNotFoundError:
            continue
        except OSError as exc:  # in a folder that cannot be searched; no name is logged
            logger.warning(
                "novafabric: a file that cannot be examined is left out of "
                "evidence_digests (%s)",
                type(exc).__name__,
            )
            continue
        entry = _digest_entry(capsule_dir, rel.as_posix())
        if entry is not None:
            digests[rel.as_posix()] = entry
    return digests


def _digest_entry(capsule_dir: Path, rel: str) -> dict[str, Any] | None:
    """``{sha256, size_bytes}`` of *rel*, streamed; None when it is not a regular file."""
    digest = hashlib.sha256()
    size = 0
    try:
        with open_capsule_file(capsule_dir, rel, operation="evidence digests") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
                size += len(chunk)
    except (CapsuleEntryError, FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
        logger.warning("novafabric: %s left out of evidence_digests: %s", rel, exc)
        return None
    return {"sha256": "sha256:" + digest.hexdigest(), "size_bytes": size}


def _naming_manifest_file(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    """*manifest* with ``_novaseal.manifest = name``: the signed payload names its file.

    ``_novaseal`` is the reserved seal-metadata block (ADR-0309); it is never part
    of ``capsule.yaml`` and every manifest comparison ignores it.
    """
    from novafabric._capsule_manifest import SEAL_MANIFEST_NAME_KEY  # noqa: PLC0415
    from novafabric.trust.novaseal.envelope import SEAL_METADATA_KEY  # noqa: PLC0415

    meta = manifest.get(SEAL_METADATA_KEY)
    merged = {**(meta if isinstance(meta, dict) else {}), SEAL_MANIFEST_NAME_KEY: name}
    return {**manifest, SEAL_METADATA_KEY: merged}


def _refuse_log_inside(capsule_dir: Path, merkle_db: Path | str) -> None:
    """The log must not be in the capsule being sealed: it would change as it seals.

    Raises:
        MerkleLocationError: *merkle_db* is a file path inside *capsule_dir*.
    """
    if not isinstance(merkle_db, Path):  # a database server, not a file
        return
    if Path(os.path.realpath(merkle_db.expanduser())).is_relative_to(
        os.path.realpath(capsule_dir)
    ):
        from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
            MerkleLocationError,
            shown_location,
        )

        raise MerkleLocationError(
            f"merkle_db {shown_location(merkle_db)} is inside the capsule being sealed. "
            "Nothing was "
            "written. Set merkle_db to a path outside every capsule."
        )


def _sealing_may_be_configured() -> bool:
    """False only when there is certainly no NovaSeal config, found without importing NovaSeal.

    Importing the package, with its cryptography, took longer than the rest of finalize,
    and most runs are not sealed. ``load_signing_profile`` stays the one that decides:
    it is asked unless both places it reads are empty, and always where its module is
    loaded already and asking costs nothing. A config that cannot be looked at (a home
    without permission, a network mount that is away) may be there: then it is asked too,
    and its error is reported.
    """
    if "novafabric.trust.novaseal.config" in sys.modules or os.environ.get(
        "NOVAFABRIC_SEAL_CONFIG"
    ):
        return True
    try:
        os.lstat(nova_home() / "novaseal.yaml")
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, RuntimeError):  # RuntimeError: no home directory can be found
        return True
    return True


def seal_capsule(capsule_dir: Path, manifest: dict[str, Any]) -> str | None:
    """Apply NovaSeal signing to *capsule_dir* if NovaSeal is configured.

    Non-blocking: any failure prints a warning and returns its reason instead of
    raising. NovaSeal is skipped entirely if no config is found. Returns ``None``
    when the capsule was sealed or sealing is not configured.
    """
    if not _sealing_may_be_configured():
        return None
    try:
        from novafabric.trust.novaseal.config import SealConfigError, load_signing_profile
        profile = load_signing_profile()
        if profile is None:
            return None  # NovaSeal not configured — skip silently

        from novafabric.trust.novaseal import KeyConfig, NovaSeal

        config = KeyConfig(
            profile=profile.profile,
            key_path=str(profile.key_path or ""),
            cert_path=str(profile.cert_path),
        )
        # The cloud profiles have no local private key, so they must sign through
        # a SigningBackend. Without this the seal fell through to the local PEM
        # branch of create_envelope() and failed with a misleading
        # "No such file or directory: 'None'" — which meant aws_kms, azure_kv and
        # gcp_kms could never actually seal a capsule.
        backend = None
        if profile.profile != "local":
            from novafabric.trust.novaseal.config import build_signing_backend

            backend = build_signing_backend(profile)
        _refuse_log_inside(capsule_dir, profile.merkle_db)
        # Closed here: an in-process capture must not leave the log's -wal behind.
        with NovaSeal(
            config=config,
            tsa_url=profile.tsa_url,
            tsa_urls=profile.tsa_urls,
            db_path=str(profile.merkle_db),
            backend=backend,
        ) as seal:
            # The signed payload names the manifest file it binds, so a verifier
            # fails a capsule whose capsule.yaml is gone or substituted instead of
            # reporting the comparison NOT PRESENT (ADR-0251 amendment, 2026-10-23).
            bundle = seal.seal(_naming_manifest_file(manifest, "capsule.yaml"))
        _write_seal_files(capsule_dir, bundle)
        return None

    except SealConfigError as exc:
        print(f"[novafabric] ⚠ NovaSeal config error: {exc}", file=sys.stderr)
        return f"NovaSeal config error: {exc}"
    except Exception as exc:
        print(f"[novafabric] ⚠ NovaSeal sealing failed (capsule is still valid): {exc}",
              file=sys.stderr)
        return f"NovaSeal sealing failed: {type(exc).__name__}: {exc}"


def _write_seal_files(capsule_dir: Path, bundle: Any) -> None:
    """Write ``.seal/`` without following a link the workload may have planted.

    ``mkdir`` never follows a link at ``.seal``, and each file is replaced by an
    atomic rename through an ``O_NOFOLLOW`` walk, so a ``.seal`` link is refused
    (the seal then fails, and the capsule is reported unsealed) instead of the
    envelope being written wherever it points.
    """
    op = "NovaSeal"
    make_capsule_dir(capsule_dir, ".seal", operation=op)
    replace_capsule_file(capsule_dir, ".seal/manifest.dsse", bundle.dsse_envelope, operation=op)
    replace_capsule_file(capsule_dir, ".seal/manifest.dsse.tsr", bundle.tsr, operation=op)
    replace_capsule_file(
        capsule_dir,
        ".seal/log-entry.json",
        json.dumps(bundle.log_entry, indent=2).encode("utf-8"),
        operation=op,
    )


def write_redacted_manifest(
    manifest: dict[str, Any],
    *,
    scanner: SecretScannerV0,
    proof: dict[str, Any],
    writer: Any,
    run_id: str,
    masking_pipeline: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Redact *manifest* as a data structure and write it as ``capsule.yaml``.

    ADR-0009: the manifest can carry a raw argv or caller-supplied labels, so it
    is redacted before it is ever written (and before it becomes the signed seal
    payload). Values are redacted in the data structure, not in serialized YAML.
    ADR-0135 maskers see it after the built-in redaction; the built-in rules then
    run once more over the masker output (folded into the same ``capsule-yaml``
    target), so they keep the last word. Returns ``(manifest, proof)``.

    What the final manifest gate would refuse is withheld here, before the first
    write, and the refusal is left on *writer* for :func:`finalize_capsule`.

    The file written here is not yet the final manifest: it carries
    ``metadata.capture_incomplete`` (:data:`CAPTURE_INCOMPLETE_KEY`) until
    :func:`finalize_capsule` replaces it, so a capture stopped in between leaves a
    capsule that reads as incomplete, never as a finished run. The returned
    manifest does not carry the marker.
    """
    manifest, target, findings = scanner.redact_manifest(manifest)
    proof = merge_scan_results(proof, [target], findings)
    if masking_pipeline is not None:
        manifest, mf, me = masking_pipeline.mask_mapping(
            manifest, "capsule.yaml", "capsule-yaml", run_id
        )
        proof = extend_masker_results(proof, mf, me)
        manifest, rt, rf = scanner.redact_manifest(manifest)
        proof = scanner.fold_rescan(proof, rt, rf)
    try:
        scanner.assert_manifest_clean(manifest)
    except ResidualSecretError as exc:
        writer.manifest_refusal = exc
        manifest, rt, rf = scanner.redact_manifest(_withhold_refused(manifest))
        # Also moves the target's after-hash off the bytes that held the value.
        proof = scanner.fold_rescan(proof, rt, rf)
    writer.write_text("capsule.yaml", _fast_yaml.dump(_marked_incomplete(manifest)))
    return manifest, proof


def _emit_lineage(capsule_dir: Path, run_id: str) -> None:
    """Write ``lineage.jsonl`` and index the run. Best-effort; never raises.

    ADR-0251 §6: emitted *before* sealing so lineage.jsonl is covered by
    evidence_digests. The writer needs only capsule.yaml, which already exists;
    index_capsule_lineage() writes outside the capsule, so its position is
    immaterial. Always written -- even for no-edge captures, the run node must be
    queryable via `nova lineage provenance <run_id>`.
    """
    try:
        from novafabric.lineage._importer import index_capsule_lineage
        from novafabric.lineage._writer import LineageWriter

        lw = LineageWriter(capsule_dir=capsule_dir, run_id=run_id)
        lineage_edges = lw.infer()
        lw.write(lineage_edges)
        index_capsule_lineage(capsule_dir, run_id=run_id)
    except Exception as _lineage_exc:
        hint = unwritable_home_hint(_lineage_exc if isinstance(_lineage_exc, OSError) else None)
        print(
            f"[novafabric] ⚠ Lineage index update failed: {_lineage_exc}\n"
            f"  {hint + ' Then run' if hint else 'Run'} "
            f"`{nova_command('nova lineage import', capsule_dir)}` to repair.",
            file=sys.stderr,
        )


def finalize_capsule(
    capsule_dir: Path,
    manifest: dict[str, Any],
    *,
    run_id: str,
    writer: Any,
    scanner: SecretScannerV0,
    proof: dict[str, Any],
    masking_pipeline: Any = None,
    before_residual: Callable[[], None] | None = None,
    after_residual: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    before_digests: Callable[[], None] | None = None,
    digests: Callable[[Path], dict[str, Any]] | None = None,
    seal: Callable[[Path, dict[str, Any]], str | None] | None = None,
) -> FinalizeResult:
    """Finalize the capsule, then give it the modes of a finished one (see the body below).

    An unfinished capsule is private (``CapsuleWriter.open``). It is widened only after
    every scan ran and the manifest gate passed; an exception leaves it private.
    """
    result = _finalize_capsule(
        capsule_dir, manifest, run_id=run_id, writer=writer, scanner=scanner, proof=proof,
        masking_pipeline=masking_pipeline, before_residual=before_residual,
        before_digests=before_digests, after_residual=after_residual, digests=digests,
        seal=seal,
    )
    getattr(writer, "publish", lambda: None)()
    return result


def _finalize_capsule(
    capsule_dir: Path,
    manifest: dict[str, Any],
    *,
    run_id: str,
    writer: Any,
    scanner: SecretScannerV0,
    proof: dict[str, Any],
    masking_pipeline: Any = None,
    before_residual: Callable[[], None] | None = None,
    after_residual: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    before_digests: Callable[[], None] | None = None,
    digests: Callable[[Path], dict[str, Any]] | None = None,
    seal: Callable[[Path, dict[str, Any]], str | None] | None = None,
) -> FinalizeResult:
    """Lineage, late scans, residual pass, proof, digests, manifest gate, seal.

    Call after ``capsule.yaml`` was written by :func:`write_redacted_manifest`
    and every other evidence file exists. *before_residual* runs immediately
    before the residual pass, for a file that must be scanned and bound but is
    only known late (``nova capture``'s ``capture-health.json``). *after_residual*
    is given the proof once that pass is done and returns the one to write; it may
    only remove bytes from a file, and updates that file's target. *before_digests*
    runs after the final redaction proof is written and before anything is hashed,
    for a file that is derived from the finished evidence and so cannot exist
    earlier (a replay's ``replay_result.yaml``): nothing may be written into the
    capsule after the seal. *digests* and *seal* default to
    :func:`evidence_digests` and :func:`seal_capsule`.

    Strict: an unexpected exception propagates (``nova capture`` keeps its
    behaviour). The manifest gate fails closed -- a residual secret in the final
    manifest is redacted, written, and the capsule is **not** sealed.
    """
    _emit_lineage(capsule_dir, run_id)

    # ADR-0009: lineage.jsonl is written after the main scan; scan it now
    # (then ADR-0135 maskers over it, same order as every other target).
    late_targets, late_findings, late_removed = scanner.scan_and_redact_refs(
        [("lineage.jsonl", "lineage")]
    )
    proof = merge_scan_results(proof, late_targets, late_findings, late_removed)
    if masking_pipeline is not None:
        from novafabric.masking._pipeline import run_or_withhold  # noqa: PLC0415

        lf, le = run_or_withhold(
            masking_pipeline, capsule_dir, run_id, targets=[("lineage.jsonl", "lineage")]
        )
        proof = extend_masker_results(proof, lf, le)

    if before_residual is not None:
        before_residual()

    # A health report that was due and could not be written (by nova capture just
    # above, or at hook release for an in-process capsule): say so in the manifest,
    # before anything reads it, is digested into it or is signed.
    if unwritten := getattr(writer, "health_unwritten", None):
        manifest["metadata"] = {
            **(manifest.get("metadata") or {}), HEALTH_UNWRITTEN_KEY: unwritten,
        }

    # Replayability at capture: what a strict mocked replay would do, classified now
    # from the redacted streams by the replay's own predicates. Written before the
    # residual pass and the digest map, so it is scanned and bound like any file.
    replayability = write_replayability(capsule_dir, manifest, writer)

    # ADR-0009 residual pass: the LAST write to any evidence file is done, so
    # rescan the whole finished capsule (late files such as replay.yaml and the
    # C2PA marker, and anything a masker rewrote) with the built-in rules, which
    # therefore have the last word. Residuals are redacted and recorded; the
    # proof's after-hashes are reconciled to the bytes on disk. Only then is
    # the one final proof written, so evidence_digests binds it.
    proof = scanner.residual_scan(proof)
    if after_residual is not None:
        proof = after_residual(proof)
    writer.write_text("redaction-proof.json", json.dumps(proof, indent=2))

    if before_digests is not None:
        before_digests()

    # ADR-0251: bind the seal to the bytes on disk. The manifest names its
    # evidence files by filename with no digest, so hash every evidence file into
    # the manifest *before* it becomes the signed payload, then rewrite
    # capsule.yaml so the file on disk and the signed payload agree.
    manifest["evidence_digests"] = (digests or evidence_digests)(capsule_dir)
    # A link or special file met here was planted after the post-workload sweep
    # (a process the workload left running): never followed or hashed, and
    # recorded as tampering in the signed manifest -- not just logged.
    record_planted_entries_in_manifest(
        manifest, find_capsule_special_entries(capsule_dir, skip_unreadable=True)
    )
    # Last gate: the final manifest (now carrying the digest map) is checked as
    # it will be written. A hit means an earlier stage missed something, so the
    # capsule is NOT sealed — sealing would sign the leak. Fail closed: the
    # manifest is redacted before it is written, and the run is reported.
    try:
        refusal = getattr(writer, "manifest_refusal", None)
        if refusal is not None:  # withheld before the first write: still not sealed
            raise refusal
        manifest_text = scanner.assert_manifest_clean(manifest)
    except ResidualSecretError as exc:
        logger.error("novafabric.secrets: %s; capsule left unsealed", exc)
        print(
            f"[novafabric] ✗ {exc}. capsule.yaml was redacted and the capsule "
            "was NOT sealed.",
            file=sys.stderr,
        )
        manifest = _withhold_refused(scanner.redact_manifest(manifest)[0])
        writer.write_text("capsule.yaml", _fast_yaml.dump(manifest))
        return FinalizeResult(
            manifest=manifest,
            sealed=False,
            unsealed_reason=f"manifest gate refused to seal: {exc}",
            replayability=replayability,
        )

    writer.write_text("capsule.yaml", manifest_text)
    # --- NovaSeal (opt-in, non-blocking) ---
    reason = (seal or seal_capsule)(capsule_dir, manifest)
    # A seal that reported a failure is not a seal, whatever it left on disk.
    sealed = reason is None and is_capsule_regular_file(capsule_dir, ".seal/manifest.dsse")
    return FinalizeResult(
        manifest=manifest,
        sealed=sealed,
        unsealed_reason=None if sealed else reason,
        replayability=replayability,
    )


def write_replayability(
    capsule_dir: Path, manifest: dict[str, Any], writer: Any
) -> dict[str, Any] | None:
    """Write ``replayability.json`` and return it; ``None`` when it could not be made.

    Fail-open, like every capture-side report: a failure is logged and leaves no
    file (readers treat an absent summary as unknown), and never fails the capture.
    """
    from novafabric.replay._replayability_summary import (  # noqa: PLC0415
        REPLAYABILITY_REF,
        assess_capsule,
        render,
    )

    try:
        summary = assess_capsule(capsule_dir, manifest, operation="replayability summary")
        writer.write_text(REPLAYABILITY_REF, render(summary))
    except Exception as exc:  # noqa: BLE001 -- a report never fails the capture
        logger.warning(
            "novafabric: %s not written: %s", REPLAYABILITY_REF,
            redact_secrets_in_text(f"{type(exc).__name__}: {exc}"),
        )
        return None
    return summary.as_dict()


def _redact_mapping(value: Any) -> Any:
    """Redact every string in *value* with the built-in rules (scanner-free)."""
    if isinstance(value, str):
        return redact_secrets_in_text(value)
    if isinstance(value, dict):
        return {_redact_mapping(k): _redact_mapping(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_mapping(v) for v in value]
    return value


def _withhold_refused(value: Any) -> Any:
    """*value* with every entry the manifest gate would refuse replaced by a marker.

    The gate reads each string on its own and the YAML text. Some rules need the key
    that names a value, so they match in the text, where redaction, which works on one
    string at a time, may not have: what the gate cannot accept is not written at all.
    """
    if isinstance(value, str):
        rules = scan_text_rule_ids(value)
        return f"[REDACTED:{rules[0]}]" if rules else value
    if isinstance(value, list):
        return [_withhold_refused(v) for v in value]
    if not isinstance(value, dict):
        return value
    out: dict[Any, Any] = {}
    for key, item in value.items():
        key, item = _withhold_refused(key), _withhold_refused(item)
        try:
            rules = scan_text_rule_ids(_fast_yaml.dump({key: item}))
        except Exception:  # noqa: BLE001 -- cannot be checked, and this path never raises
            rules = ["unreadable"]
        out[key] = f"[REDACTED:{rules[0]}]" if rules else item
    return out


def _with_finalization_error(manifest: dict[str, Any], reason: str) -> dict[str, Any]:
    """*manifest* with ``metadata.finalization_error``, redacted with the built-in rules
    (an exception message is not trusted, and neither is the rest of the manifest)."""
    out = dict(manifest)
    metadata = dict(out.get("metadata") or {})
    metadata[FINALIZATION_ERROR_KEY] = reason
    out["metadata"] = metadata
    # The names and flags first: redacted string by string, a value loses both.
    redacted: dict[str, Any] = _withhold_refused(_redact_mapping(mask_named_values(out)))
    return redacted


def _record_unsealed(
    capsule_dir: Path, manifest: dict[str, Any], writer: Any, reason: str
) -> dict[str, Any]:
    """Leave the capsule unsealed and say why in ``metadata.finalization_error``.

    A partial ``.seal/`` is removed: the manifest is rewritten here, so no
    signature in it could match.
    """
    shutil.rmtree(capsule_dir / ".seal", ignore_errors=True)
    redacted = _with_finalization_error(manifest, reason)
    writer.write_text("capsule.yaml", _fast_yaml.dump(redacted))
    return redacted


#: Public name for the orchestrator (``nova capture``), which records the reason
#: the same way.
record_unsealed = _record_unsealed


def finalize_in_process_capsule(
    capsule_dir: Path,
    manifest: dict[str, Any],
    *,
    run_id: str,
    writer: Any,
    incomplete_reason: str | None = None,
    before_digests: Callable[[], None] | None = None,
    masking_pipeline: Any = None,
) -> FinalizeResult:
    """Finalize a capsule written inside the user's process. Never raises.

    From here on the writer takes no more records, and once this returns nothing at
    all, so a callback that arrives late cannot change the finished capsule
    (ADR-0224). See :func:`_finalize_written_capsule` for the steps.
    """
    getattr(writer, "_seal_appends", lambda: None)()
    try:
        return _finalize_written_capsule(
            capsule_dir, manifest, run_id=run_id, writer=writer,
            incomplete_reason=incomplete_reason, before_digests=before_digests,
            masking_pipeline=masking_pipeline,
        )
    finally:
        getattr(writer, "_seal_writes", lambda: None)()
        _let_go_of_run_lock(capsule_dir, writer)


def _let_go_of_run_lock(capsule_dir: Path, writer: Any) -> None:
    """This process is done with the capsule, however finalization ended.

    A successful one has already dropped the lock (``publish``). An unscanned
    capsule keeps the lock file, unlocked, so recovery sees a run that is over.
    So does an empty one whose lock names its call: with the store full, that file
    is all that says which call it was.
    """
    release = getattr(writer, "release_lock", None)
    if release is None:
        return
    unredacted = holds_unredacted_streams(capsule_dir)
    # Only without a capsule.yaml: one that exists names the call itself, and deleting
    # such a capsule would leave the lock behind.
    named = (
        not unredacted
        and getattr(writer, "lock_fd", None) is not None
        and incomplete_capsule_kind(capsule_dir) == "no-manifest"
        and unfinished_call(capsule_dir) is not None
    )
    release(keep_file=unredacted or named)
    if named:  # nothing is left to withhold
        _run_lock.unmark_masked(capsule_dir.parent, capsule_dir.name)


def _finalize_written_capsule(
    capsule_dir: Path,
    manifest: dict[str, Any],
    *,
    run_id: str,
    writer: Any,
    incomplete_reason: str | None = None,
    before_digests: Callable[[], None] | None = None,
    masking_pipeline: Any = None,
) -> FinalizeResult:
    """Finalize a capsule written inside the user's process. Never raises.

    For the framework adapters and the ``@agent`` decorator. The caller has
    written every workload file plus ``env.lock`` and ``replay.yaml``; this runs
    the main secret scan over them, then the same two steps ``nova capture`` runs
    (:func:`write_redacted_manifest`, :func:`finalize_capsule`), in the same order.

    Any exception is caught: the capsule is left unsealed, the reason is recorded
    in ``metadata.finalization_error`` and logged, and the caller's own result or
    exception is untouched. If the main secret scan itself did not complete, no
    ``capsule.yaml`` is written: its presence is what says the streams were scanned
    (:func:`~novafabric._capsule_incomplete.holds_unredacted_streams`), so commands
    refuse the capsule until ``nova doctor --recover`` redacts it. A gate refusal
    or a failed seal is recorded the same way; a capsule with no signing profile
    is simply unsealed (ADR-0301).

    *masking_pipeline* runs the project's maskers (ADR-0135) where ``nova capture``
    runs them. A masking step that raises before ``capsule.yaml`` is masked is
    treated like a main secret scan that did not complete: no proof and no
    ``capsule.yaml``, so the caller never takes an unmasked capsule for a finished
    one.

    *incomplete_reason* is for a caller whose own capture step failed (an
    ``env.lock`` that could not be written): every scan still runs, but the
    capsule is never sealed — a signature over a capsule known to be incomplete
    would vouch for it — and the reason is recorded the same way.
    """
    proof: dict[str, Any] | None = None
    try:
        # NovaFabric's own traffic here (a timestamp request, a KMS signature) is
        # not evidence of this run or of any run still open (ADR-0224).
        with suppressed_capture():
            scanner = SecretScannerV0(capsule_dir=capsule_dir, run_id=run_id, all_streams=True)
            scanned = scanner.scan_and_redact()
            if masking_pipeline is not None:
                findings, errors = masking_pipeline.run(capsule_dir, run_id=run_id)
                scanned = extend_masker_results(scanned, findings, errors)
            scanned = settle_masked_media(capsule_dir, scanner, scanned)
            # With maskers, ``proof`` stays unset until the manifest is masked too:
            # a capsule not masked that far counts as unscanned (see above).
            if masking_pipeline is None:
                proof = scanned
            manifest, proof = write_redacted_manifest(
                manifest, scanner=scanner, proof=scanned, writer=writer, run_id=run_id,
                masking_pipeline=masking_pipeline,
            )
            result = finalize_capsule(
                capsule_dir, manifest, run_id=run_id, writer=writer, scanner=scanner,
                proof=proof, masking_pipeline=masking_pipeline,
                before_digests=before_digests,
                seal=None if incomplete_reason is None else (lambda *_: incomplete_reason),
            )
    except Exception as exc:  # noqa: BLE001 — never fail the user's call
        reason = f"finalization failed: {type(exc).__name__}: {exc}"
        logger.warning(
            "novafabric: in-process capsule %s left unsealed: %s",
            run_id, redact_secrets_in_text(reason),
        )
        if proof is None:  # the streams may be raw: see the docstring
            logger.warning(
                "novafabric: capsule %s was not scanned for secrets and has no capsule.yaml; "
                "run `nova doctor --recover` to redact it", run_id,
            )
            return FinalizeResult(
                manifest=_with_finalization_error(manifest, reason),
                sealed=False, unsealed_reason=reason,
            )
        try:
            if not (capsule_dir / "redaction-proof.json").exists():
                writer.write_text("redaction-proof.json", json.dumps(proof, indent=2))
            manifest = _record_unsealed(capsule_dir, manifest, writer, reason)
        except Exception:  # noqa: BLE001 — the disk itself may be the failure
            logger.exception("novafabric: could not record the finalization failure")
        return FinalizeResult(manifest=manifest, sealed=False, unsealed_reason=reason)

    if result.unsealed_reason is None:
        return result
    try:
        recorded = _record_unsealed(capsule_dir, result.manifest, writer, result.unsealed_reason)
    except Exception:  # noqa: BLE001
        logger.exception("novafabric: could not record why the capsule is unsealed")
        recorded = result.manifest
    return FinalizeResult(
        manifest=recorded, sealed=False, unsealed_reason=result.unsealed_reason,
        replayability=result.replayability,
    )
