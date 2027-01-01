from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn

import typer
import yaml
from rich.console import Console

from novafabric import _bounded_yaml
from novafabric import _paths as _nf_paths
from novafabric._capsule_fs import (
    CapsuleEntryError,
    read_capsule_file,
    read_capsule_text_or_none,
    read_required_capsule_member,
    replace_capsule_file,
)
from novafabric._command_line import gap, nova_command
from novafabric._safe_path import atomic_write_bytes, fsync_dir
from novafabric.capsule._manifest_write import FORCE_UNSEAL_FLAG, is_sealed
from novafabric.capsule._relist import (
    RelistError,
    carried_forward,
    explained_by_redaction,
    matching_entries,
    moved_by_redaction,
    relist,
    relist_lock,
    shown,
    shown_names,
    shown_skips,
    stale_entries,
)
from novafabric.capsule._unseal import (
    PartlyUnsealedError,
    UnsealError,
    UnsealEvent,
    finish_unseal,
    has_unfinished_unseal,
    manifest_after_unseal,
    unseal_capsule,
)
from novafabric.capture._redaction_limit import (
    DEFAULT_TIME_LIMIT_SECONDS,
    ENV_TIME_LIMIT,
    MAX_TIME_LIMIT_SECONDS,
    MIN_TIME_LIMIT_SECONDS,
    CapsuleChangedError,
    RedactionTimeLimitError,
    StagedRedaction,
    UnreadableFolderError,
    resolve_time_limit,
    time_limit,
)
from novafabric.capture.finalize import settle_redacted_media
from novafabric.capture.key_notice import credential_warning
from novafabric.capture.secrets import (
    _RULES,
    _VALID_STRATEGIES,
    SecretScannerV0,
    recompute_chain_hash,
)
from novafabric.cli._key_notice import print_warning
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


def _get_pepper() -> bytes:
    """Read NOVA_PII_PEPPER env var.  Raises if not set."""
    raw = os.environ.get("NOVA_PII_PEPPER", "")
    if not raw:
        console.print(
            "[red]✗[/red] NOVA_PII_PEPPER env var is not set.  "
            "Set it to the same secret value used during capture."
        )
        raise typer.Exit(code=1)
    return raw.encode("utf-8")


def _hmac_subject(pepper: bytes, subject_id: str) -> str:
    mac = hmac.new(pepper, subject_id.encode("utf-8"), hashlib.sha256)
    return "sha256:" + mac.hexdigest()


def subject_proof_cmd(
    subject_id: str = typer.Argument(
        ...,
        help="Data-subject identifier to look up in the redaction index.",
    ),
    db_path: Path | None = typer.Option(
        None,
        "--db",
        help=(
            "Path to the redaction_subject_idx SQLite database.  "
            "Defaults to $NOVAFABRIC_HOME/compliance/redaction_subject_idx.db"
        ),
    ),
    key: Path | None = typer.Option(
        None,
        "--key",
        exists=True,
        dir_okay=False,
        readable=True,
        help="Path to an ed25519 private key for signing the proof report.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Path to write the redaction_proof_report.json.  Defaults to stdout.",
    ),
) -> None:
    """Report the redaction records indexed for a data subject (GDPR Art.17 evidence).

    Looks the subject up in the local redaction index; capsules are not re-checked.
    Exits 1 and writes nothing when the index does not exist.
    Requires NOVA_PII_PEPPER env var (same value used during capture).

    Scope: single capsule.

    \b
    Examples:
      NOVA_PII_PEPPER=secret nova subject-proof user@example.com --output proof.json
    """
    require_local_path(db_path, "--db")
    try:
        from novafabric.compliance.pii.index import RedactionSubjectIndex
    except ImportError as exc:
        console.print(f"[red]✗[/red] compliance module not available: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    pepper = _get_pepper()
    subject_hmac = _hmac_subject(pepper, subject_id)

    if db_path is None:
        home = _nf_paths.nova_home()
        db_path = home / "compliance" / "redaction_subject_idx.db"

    # Without the index nothing was looked up, so there is nothing to report or
    # sign: "no records" and "no index" are different answers.
    if not db_path.exists():
        err_console.print(
            f"[red]✗[/red] Redaction index not found at {escape(str(db_path))} — "
            "no proof written",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    with RedactionSubjectIndex(db_path=db_path) as idx:
        records = idx.lookup_subject(subject_hmac)

    report: dict[str, Any] = {
        "subject_id_hmac": subject_hmac,
        "records": [
            {
                "capsule_id": r.capsule_id,
                "field_path": r.field_path,
                "legal_basis": r.legal_basis,
                "redacted_at_utc": r.redacted_at_utc,
            }
            for r in records
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    # Optionally sign the report.
    if key is not None:
        try:
            import base64

            from novafabric.evidence.signing import LocalSigner
            signer = LocalSigner(key)
            canonical = json.dumps(report, sort_keys=True, separators=(",", ":"))
            sig = signer.sign(canonical.encode("utf-8"))
            report["signature"] = {
                "keyid": signer.keyid,
                "sig": base64.b64encode(sig).decode("ascii"),
            }
        except Exception as exc:
            # --key asked for a signed proof: an unsigned one is not what was asked
            # for, so nothing is written (review cli-b-10).
            err_console.print(
                f"[red]✗[/red] signing failed: {escape(str(exc))} — no proof written",
                soft_wrap=True,
            )
            raise typer.Exit(code=1) from None

    report_json = json.dumps(report, indent=2)

    if output is not None:
        from novafabric.cli._sealed_output import refuse_chosen_output  # noqa: PLC0415

        # A new report removes or replaces the seal of the earlier one beside it. A
        # directory takes no report: the write below says so.
        if not output.is_dir():
            refuse_chosen_output(output.with_suffix(".seal.json"))
        output.parent.mkdir(parents=True, exist_ok=True)
        with _proof_pair_lock(output.parent):
            _write_proof_report(output, report_json.encode("utf-8"))
            console.print(
                f"[green]✓[/green] redaction proof report written: {escape(output)} "
                f"({len(report['records'])} records for subject)"
            )
            # Attempt NovaSeal document sealing (G-CROSS-004 / FR-03)
            _try_seal_proof_report(output, report_json.encode("utf-8"))
    else:
        # Plain stdout, never the Rich console: it wraps at the terminal width,
        # reads ``[...]`` as markup and colours numbers when colour is forced.
        typer.echo(report_json)


@contextmanager
def _proof_pair_lock(directory: Path) -> Iterator[None]:
    """One writer of a report and its seal at a time (``flock`` on their directory).

    Where the directory cannot be locked, the write runs unlocked.
    """
    try:
        import fcntl  # noqa: PLC0415

        fd = os.open(directory, os.O_RDONLY)
    except (ImportError, OSError):
        yield
        return
    try:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write_proof_report(report_path: Path, data: bytes) -> None:
    """Replace the report, never leaving the seal of an earlier report beside it.

    The old seal is moved aside first, so a kill at any point leaves a report that
    is unsealed or sealed by its own seal. A failed report write moves it back,
    which writes no data and so also works on a full disk. A pipe or device
    (``/dev/stdout``) is written as is.
    """
    if report_path.exists() and not report_path.is_file():
        report_path.write_bytes(data)
        return
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    seal_path = report_path.with_suffix(".seal.json")
    aside = None
    if seal_path.is_file():
        check_export_target(seal_path)
        aside = seal_path.with_name(f".nf-seal-{os.getpid()}.old")
        os.replace(seal_path, aside)
        fsync_dir(seal_path.parent)
    try:
        # Resolved, so a linked --output keeps its link and the target is replaced.
        atomic_write_bytes(report_path.resolve(), data, mode=None)
    except BaseException:
        if aside is not None:
            os.replace(aside, seal_path)
        raise
    if aside is not None:
        aside.unlink(missing_ok=True)


def _try_seal_proof_report(report_path: Path, proof_bytes: bytes) -> None:
    """Sign the proof report with NovaSeal if configured (G-CROSS-004 / FR-03).

    Writes ``<report_path>.seal.json`` alongside the report.
    Silently skips if NovaSeal is not configured.
    """
    try:
        from novafabric.trust.novaseal.config import SealConfigError, load_signing_profile
        profile = load_signing_profile()
    except SealConfigError as exc:
        console.print(
            f"[yellow]⚠[/yellow] NovaSeal config error — proof report not sealed: {escape(exc)}"
        )
        return
    except Exception as exc:
        console.print(
            f"[yellow]⚠[/yellow] NovaSeal unavailable — proof report not sealed: {escape(exc)}"
        )
        return

    if profile is None or profile.cert_path is None:
        # NovaSeal not configured; skip silently (not an error for typical usage)
        return

    try:
        from novafabric.trust.novaseal.envelope import (
            SigningIntent,
            bind_intent,
            create_envelope,
        )

        # ADR-0309: the intent is signed inside the payload, not only labelled.
        # "authored": the signer produced this report from the index; no capsule
        # was re-checked, so it is not a verification.
        payload = json.dumps(
            bind_intent(json.loads(proof_bytes), SigningIntent.AUTHORED),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        # A KMS profile has no local key: it signs through its backend, as
        # capture does.
        backend = None
        if profile.profile != "local":
            from novafabric.trust.novaseal.config import build_signing_backend

            backend = build_signing_backend(profile)
        dsse_bytes = create_envelope(
            payload,
            profile.key_path or Path(),
            profile.cert_path,
            intent=SigningIntent.AUTHORED,
            backend=backend,
        )
        seal_path = report_path.with_suffix(".seal.json")
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(seal_path)
        # Evidence: replaced in one step, never left half written.
        atomic_write_bytes(seal_path, dsse_bytes, mode=None)
        console.print(f"[green]✓[/green] Proof report sealed: {escape(seal_path)}")
    except Exception as exc:
        console.print(
            f"[yellow]⚠[/yellow] NovaSeal signing failed — proof report not sealed: {escape(exc)}"
        )


def _read_proof(path: Path) -> dict[str, Any]:
    """Read a redaction proof, or exit 2 when it cannot be read or used."""
    text = read_capsule_text_or_none(path.parent, path.name, operation="nova redact")
    try:
        proof = None if text is None else json.loads(text)
    except (ValueError, RecursionError):
        proof = None
    if not isinstance(proof, dict) or not _is_usable_proof(proof):
        console.print(
            f"[red]✗[/red] {escape(path.name)} cannot be used: expected a regular file "
            "holding a redaction proof with a findings list"
        )
        raise typer.Exit(code=2)
    return proof


def _proof_as_it_is(path: Path) -> str | None:
    """The proof file's text now, to tell whether it was written during a scan."""
    if not os.path.lexists(path):
        return None
    return read_capsule_text_or_none(path.parent, path.name, operation="nova redact")


_FORCE_REDACT = nova_command(
    "nova redact", gap("capsule"), options=[FORCE_UNSEAL_FLAG, ("--rationale", gap("why"))]
)

#: Why a sealed capsule is not rescanned: the seal holds one SHA-256 per evidence file,
#: and a rescan replaces ``redaction-proof.json`` and any file it redacts.
SEALED_REFUSAL = (
    "capsule is sealed: a rescan rewrites redaction-proof.json (and any file it "
    "redacts), which the seal in .seal/ binds. Nothing was changed. To redact it "
    f"anyway, run `{_FORCE_REDACT}`: "
    "the seal is removed, kept under a new name, and the capsule is recorded as unsealed."
)


#: File names in one audit entry; ``redacted_files_count`` always has the full number.
_MAX_FILES_IN_ENTRY = 20


def _warn(message: str) -> None:
    console.print(f"[yellow]warning[/yellow]: {escape(message)}", soft_wrap=True)


def _partly_unsealed(exc: PartlyUnsealedError) -> NoReturn:
    console.print(
        "[yellow]⊘ UNSEALED, nothing redacted[/yellow]: the seal was removed "
        f"(kept at {escape(exc.seal_moved_to)}/), then {escape(str(exc))}. "
        f"{escape(exc.advice)}",
        soft_wrap=True,
    )
    raise typer.Exit(code=2)


def _unseal(capsule_dir: Path, reason: str) -> UnsealEvent:
    """Remove the seal right before the first write; exit 2 when it cannot be done."""
    try:
        event = unseal_capsule(
            capsule_dir, reason=reason, command="nova redact", warn=_warn
        )
    except PartlyUnsealedError as exc:
        _partly_unsealed(exc)
    except (UnsealError, OSError) as exc:
        console.print(f"[red]✗[/red] not unsealed: {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=2) from None
    console.print(
        f"[yellow]⊘ UNSEALED[/yellow]: the seal was removed and kept at "
        f"{escape(event.seal_moved_to)}/; unseal-record.json says who, when and why.",
        soft_wrap=True,
    )
    return event


@contextmanager
def _exit_when_held() -> Iterator[None]:
    """Exit 2 with the refusal of a legal hold or WORM lock raised in the block."""
    from novafabric.server.capsule_delete import DeleteBlockedError  # noqa: PLC0415 - heavy

    try:
        yield
    except DeleteBlockedError as exc:
        console.print(
            f"[red]✗[/red] {escape(str(exc))} Nothing was changed.", soft_wrap=True
        )
        raise typer.Exit(code=2) from None


def _refuse_when_held(capsule_dir: Path) -> None:
    """Exit 2 when a legal hold or WORM lock keeps the capsule as it is, or may do so."""
    from novafabric.server.capsule_delete import check_rewritable  # noqa: PLC0415 - heavy

    with _exit_when_held():
        check_rewritable(capsule_dir)


def _keep_holds_out(held: contextlib.ExitStack, capsule_dir: Path) -> None:
    """Read the holds again, and let none be placed until *held* closes; exit 2 if refused.

    Called after the scan and before the first write, so a placement waits only for
    the writes.
    """
    from novafabric.server.capsule_delete import rewrite_guard  # noqa: PLC0415 - heavy

    with _exit_when_held():
        held.enter_context(rewrite_guard(capsule_dir))


@contextmanager
def _recorded(capsule_dir: Path) -> Iterator[dict[str, Any]]:
    """Write one chained audit entry for the change made in the block; exit 1 if it cannot."""
    from novafabric.audit._rewrite import (  # noqa: PLC0415
        RewriteNotRecordableError,
        RewriteUnrecordedError,
        recorded_rewrite,
    )

    try:
        with recorded_rewrite(capsule_dir, command="nova redact", actor="cli-user") as details:
            yield details
    except RewriteNotRecordableError as exc:
        err_console.print(
            f"[red]✗[/red] nothing was changed: {escape(str(exc))}", soft_wrap=True
        )
        raise typer.Exit(code=1) from None
    except RewriteUnrecordedError as exc:
        typer.echo(f"Error: {exc}", err=True)  # plain: the record is JSON
        raise typer.Exit(code=1) from None


def _finish_unseal(capsule_dir: Path) -> None:
    """Before the first write to an unsealed capsule: finish an interrupted unseal."""
    try:
        kept = finish_unseal(capsule_dir, command="nova redact", warn=_warn)
    except PartlyUnsealedError as exc:
        _partly_unsealed(exc)
    except (UnsealError, OSError) as exc:
        console.print(f"[red]✗[/red] nothing redacted: {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=2) from None
    if kept is not None:
        console.print(
            "[yellow]⊘[/yellow] finished the earlier unseal: evidence_digests is "
            f"kept in {escape(kept)}",
            soft_wrap=True,
        )


@contextmanager
def _writes(*, seal_removed: bool) -> Iterator[None]:
    """Say what state the capsule is in when the writes of its redaction do not finish.

    They are made one file after another, then the proof, so some may have been made.
    """
    try:
        yield
    except BaseException:  # Ctrl-C too
        err_console.print(
            "[red]✗[/red] the writes did not finish: the capsule may be partly redacted "
            "and has no new redaction proof. Treat it as not redacted, fix the cause and "
            "run `nova redact` again.",
            soft_wrap=True,
        )
        if seal_removed:
            err_console.print("Its seal had already been removed.", soft_wrap=True)
        raise


def _clear_copies(
    forget: Callable[[], list[str]], entry: dict[str, Any]
) -> list[str]:
    """Run *forget* on the derived copies; return the databases it could not clear.

    Call it outside :func:`relist_lock`: a writer may hold ``registry.db`` while it
    waits for that lock.
    """
    entry["derived_copies_cleared"] = False
    try:
        left = forget()
    except BaseException:  # Ctrl-C: the databases' own errors are returned, not raised
        err_console.print(
            "[red]✗[/red] clearing the copies of the earlier text did not finish: it may "
            "remain in the search index, the runs list, the lineage graph or the query "
            "cache. Run `nova redact` again.",
            soft_wrap=True,
        )
        raise
    entry["derived_copies_cleared"] = not left
    return left


def _say_copies_left(copies_left: list[str], *, redacted: bool) -> None:
    if not copies_left:
        return
    subject = "the capsule is redacted, but its" if redacted else "the capsule's"
    err_console.print(
        f"[red]✗[/red] {escape(subject)} earlier text may remain in "
        f"{escape(', '.join(copies_left))}. Stop what is using it (`nova serve`) and "
        "run `nova redact` again.",
        soft_wrap=True,
    )


def _is_usable_proof(proof: dict[str, Any]) -> bool:
    findings = proof.get("findings")
    return (
        isinstance(findings, list)
        and all(
            isinstance(f, dict)
            and isinstance(f.get("finding_id"), str)
            and isinstance(f.get("rule_id"), str)
            for f in findings
        )
        and isinstance(proof.get("unsafe_skips", []), list)
    )


def _write_proof(path: Path, proof: dict[str, Any]) -> None:
    # Atomic replace: whatever sits at *path* is replaced, never written through.
    replace_capsule_file(
        path.parent,
        path.name,
        json.dumps(proof, indent=2).encode("utf-8"),
        operation="nova redact",
    )


def _earlier_proof(path: Path) -> dict[str, Any]:
    """The capsule's redaction proof as it is; empty when there is none to use."""
    try:
        proof = json.loads(_proof_as_it_is(path) or "")
    except (ValueError, RecursionError, OSError, CapsuleEntryError):
        return {}
    return proof if isinstance(proof, dict) else {}


def _say_accepted(
    accepted: Iterable[str],
    proof: dict[str, Any],
    entry: dict[str, Any],
    *,
    skips_dropped: bool,
) -> None:
    """Name each file accepted on the earlier proof's word, and print the proof's skips."""
    if not accepted:
        return
    names = shown_names(accepted)
    skips = shown_skips(proof)
    recorded = proof.get("unsafe_skips")
    total = len(recorded) if isinstance(recorded, list) else 0
    entry["accepted_through_proof"] = names[:_MAX_FILES_IN_ENTRY]
    entry["accepted_through_proof_count"] = len(names)
    console.print(
        f"[yellow]![/yellow] {len(names)} file(s) did not match capsule.yaml's "
        "evidence_digests and were accepted on the word of the earlier redaction proof, "
        "which is not signed: check them before you propose the capsule.",
        soft_wrap=True,
    )
    for name in names:
        console.print(f"    {escape(name)}", highlight=False, soft_wrap=True)
    dropped = " (dropped by --clear-unsafe-skips)" if total and skips_dropped else ""
    console.print(
        f"  unsafe_skips in that proof: {escape(total)}{escape(dropped)}", highlight=False
    )
    for skip in skips:
        console.print(
            f"    finding {escape(skip['finding_id'])} rule {escape(skip['rule_id'])} "
            f"by {escape(skip['decided_by'])} at {escape(skip['decided_at'])}: "
            f"{escape(skip['rationale'])}",
            highlight=False,
            soft_wrap=True,
        )
    if total > len(skips):
        console.print(f"    (+{escape(total - len(skips))} more in redaction-proof.json)")


def _relist_and_say(
    capsule_dir: Path,
    listed: dict[str, str],
    entry: dict[str, Any],
    *,
    created: tuple[str, ...] = (),
) -> None:
    """List the rewritten files in evidence_digests again, and say what still differs."""
    try:
        changed = relist(capsule_dir, listed, created=created)
    except RelistError as exc:
        console.print(
            f"[red]✗[/red] redacted, but capsule.yaml's evidence_digests was not updated: "
            f"{escape(str(exc))}. Fix the cause and run `nova redact` again: it lists what "
            "the redaction proof accounts for and names any other file.",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from None
    if changed:
        entry["relisted_files_count"] = len(changed)
        console.print(
            f"[yellow]![/yellow] capsule.yaml's evidence_digests updated for "
            f"{len(changed)} rewritten file(s): propose the capsule again, an earlier "
            "proposal or approval signs the old capsule.yaml.",
            soft_wrap=True,
        )
    if stale := stale_entries(capsule_dir):
        console.print(
            f"[yellow]![/yellow] {len(stale)} file(s) do not match capsule.yaml's "
            f"evidence_digests and were not listed again: {escape(shown(stale))}. "
            "This redaction does not account for the difference, so "
            "`nova seal verify` will not pass.",
            soft_wrap=True,
        )


def _parse_overrides(items: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw in items:
        if ":" not in raw:
            raise typer.BadParameter(
                f"--strategy-override must be 'rule_id:strategy', got {raw!r}"
            )
        rule_id, strategy = (part.strip() for part in raw.split(":", 1))
        # An override for a rule that does not exist would be silently ignored.
        known = sorted(str(r["id"]) for r in _RULES)
        if rule_id not in known:
            raise typer.BadParameter(
                f"--strategy-override: unknown rule_id {rule_id!r}; known: {', '.join(known)}"
            )
        if strategy not in _VALID_STRATEGIES:
            raise typer.BadParameter(
                f"--strategy-override: unknown strategy {strategy!r}; "
                f"expected one of {', '.join(sorted(_VALID_STRATEGIES))}"
            )
        parsed[rule_id] = strategy
    return parsed


def _run_id_for_capsule(capsule_dir: Path) -> str:
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    try:
        manifest = _bounded_yaml.safe_load(
            read_required_capsule_member(capsule_dir / "capsule.yaml", operation="nova redact")
            or ""
        )
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise typer.BadParameter(
            f"capsule.yaml in {capsule_dir} cannot be read as YAML"
        ) from exc
    run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
    if not isinstance(run_id, str):
        raise typer.BadParameter(
            f"capsule.yaml in {capsule_dir} is missing a string run_id"
        )
    return run_id


def redact_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    strategy_override: list[str] = typer.Option(
        [],
        "--strategy-override",
        help=(
            "Override redaction strategy for a rule. Format: 'rule_id:strategy' where "
            "strategy is one of {mask,hash,drop}. Repeatable."
        ),
    ),
    mark_unsafe_skip: list[str] = typer.Option(
        [],
        "--mark-unsafe-skip",
        help=(
            "Mark a finding_id as user-acknowledged false positive. "
            "Requires --rationale. Repeatable."
        ),
    ),
    rationale: str | None = typer.Option(
        None,
        "--rationale",
        help="Rationale recorded with --mark-unsafe-skip entries. Required when marking.",
    ),
    clear_unsafe_skips: bool = typer.Option(
        False,
        "--clear-unsafe-skips",
        help="Drop existing unsafe_skips entries before writing the proof.",
    ),
    review: bool = typer.Option(
        False,
        "--review",
        help="Interactive triage of findings (requires a TTY). Stub in v0.4.",
    ),
    force_unseal: bool = typer.Option(
        False,
        FORCE_UNSEAL_FLAG,
        help=(
            "Redact a sealed capsule: remove its seal first (kept under a new name, "
            "never deleted) and record it, so `nova verify` reports the capsule as "
            "unsealed. Requires --rationale."
        ),
    ),
    time_limit_seconds: int | None = typer.Option(
        None,
        "--time-limit",
        min=MIN_TIME_LIMIT_SECONDS,
        max=MAX_TIME_LIMIT_SECONDS,
        help=(
            "Seconds the scan may take. At the limit nothing is redacted or rewritten "
            f"and the command exits 2. Default: {DEFAULT_TIME_LIMIT_SECONDS}, or "
            f"{ENV_TIME_LIMIT}."
        ),
    ),
) -> None:
    """Re-scan a capsule and redact any detected secrets.

    Matches the built-in credential rules (API keys and tokens) and rewrites
    redaction-proof.json, which carries a chain hash and no signature.

    A sealed capsule is refused (exit 2) and left untouched. --force-unseal
    with --rationale removes the seal, records why, then redacts.

    In a capsule that was never sealed, each rewritten file that matched its
    evidence_digests entry is listed again with its new digest, so propose the
    capsule again afterwards. A file that did not match stays as listed and is
    named. Running this again also lists the files an older release's redaction
    rewrote, where its redaction proof accounts for the difference. The proof has
    no signature: those files are named and its unsafe_skips printed, so check
    them before you propose the capsule.

    While a legal hold is active, a retention binding with legal_hold: true
    matches the capsule, or a WORM lock is on the run, nothing is changed
    (exit 2). No flag overrides this.

    The scan has a time limit (--time-limit). Every file it reads is scanned before any is
    written: at the limit the capsule is as it was, so treat it as not redacted. The
    writes then go file by file: if they stop part way (a full disk, Ctrl-C), the
    capsule is partly redacted and has no new proof.

    Scope: single capsule.

    \b
    Examples:
      nova redact path/to/my-capsule/
    """
    proof_path = capsule_dir / "redaction-proof.json"

    if review and not sys.stdin.isatty():
        console.print(
            "[red]✗[/red] --review requires an interactive TTY; "
            "rerun in a terminal or use --strategy-override / --mark-unsafe-skip."
        )
        raise typer.Exit(code=2)

    if mark_unsafe_skip and not rationale:
        console.print("[red]✗[/red] --mark-unsafe-skip requires --rationale")
        raise typer.Exit(code=1)

    sealed = is_sealed(capsule_dir)
    if sealed and not force_unseal:
        console.print(f"[red]✗[/red] {escape(SEALED_REFUSAL)}", soft_wrap=True)
        raise typer.Exit(code=2)
    if sealed and not rationale:
        console.print(
            "[red]✗[/red] --force-unseal requires --rationale (why the seal is removed)"
        )
        raise typer.Exit(code=1)

    overrides = _parse_overrides(list(strategy_override))
    try:
        limit = resolve_time_limit(time_limit_seconds)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    metadata_only = (
        not overrides
        and not review
        and (clear_unsafe_skips or mark_unsafe_skip)
    )
    if mark_unsafe_skip and not metadata_only:
        # A re-scan issues new finding_ids, so no id given now can be in its proof.
        # Refused here: scanning first would rewrite files (and unseal) for nothing.
        console.print(
            f"[red]✗[/red] finding_id {escape(', '.join(mark_unsafe_skip))} not present "
            "in re-scan proof: a re-scan issues new finding_ids. Mark findings without "
            "--strategy-override or --review. Nothing was changed.",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)

    _refuse_when_held(capsule_dir)

    if metadata_only:
        if not os.path.lexists(proof_path):
            console.print(
                f"[red]✗[/red] missing redaction-proof.json in {escape(capsule_dir)}"
            )
            raise typer.Exit(code=1)
        proof = _read_proof(proof_path)
        skips_before = list(proof.get("unsafe_skips", []))
        if clear_unsafe_skips:
            proof["unsafe_skips"] = []
        if mark_unsafe_skip:
            assert rationale is not None  # guarded above
            existing_ids = {f["finding_id"] for f in proof["findings"]}
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            for fid in mark_unsafe_skip:
                if fid not in existing_ids:
                    console.print(
                        f"[red]✗[/red] finding_id {escape(fid)} not present in current proof"
                    )
                    raise typer.Exit(code=1)
                rule_id = next(
                    f["rule_id"] for f in proof["findings"] if f["finding_id"] == fid
                )
                proof.setdefault("unsafe_skips", []).append({
                    "finding_id": fid,
                    "rule_id": rule_id,
                    "rationale": rationale,
                    "decided_by": "cli",
                    "decided_at": now,
                })
        proof = recompute_chain_hash(proof)
        with _recorded(capsule_dir) as entry, contextlib.ExitStack() as held:
            _keep_holds_out(held, capsule_dir)
            entry["cleared_unsafe_skips"] = clear_unsafe_skips
            entry["replaced_unsafe_skips"] = len(skips_before) if clear_unsafe_skips else 0
            entry["marked_unsafe_skips"] = len(mark_unsafe_skip)
            if sealed:
                assert rationale is not None  # guarded above
                entry["seal_moved_to"] = _unseal(capsule_dir, rationale).seal_moved_to
            else:
                _finish_unseal(capsule_dir)
            with relist_lock(capsule_dir):
                listed = matching_entries(capsule_dir, [proof_path.name])
                _write_proof(proof_path, proof)
                _relist_and_say(capsule_dir, listed, entry)
        if mark_unsafe_skip and (
            notice := credential_warning(
                {"rationale": rationale},
                kept_in="redaction-proof.json and every export of the capsule",
            )
        ):
            print_warning(notice)
        console.print(
            f"[green]✓[/green] proof updated: {escape(proof_path.name)} "
            f"(unsafe_skips={len(proof.get('unsafe_skips', []))})"
        )
        return

    # Re-scan path: run scanner with optional overrides; carry over unsafe_skips.
    from novafabric.registry.redaction_purge import forget_redacted_text  # noqa: PLC0415

    run_id = _run_id_for_capsule(capsule_dir)
    prior_unsafe_skips: list[dict[str, Any]] = []
    prior_proof_id = None
    earlier_proof = _earlier_proof(proof_path)
    proof_before = _proof_as_it_is(proof_path)  # taken before it is read below
    if os.path.lexists(proof_path) and not clear_unsafe_skips:
        prior = _read_proof(proof_path)
        prior_unsafe_skips = list(prior.get("unsafe_skips", []))
        prior_proof_id = str(prior.get("proof_id"))[:64]  # from the capsule: bounded

    copies_left: list[str] = []
    with _recorded(capsule_dir) as entry:
        entry["replaced_proof_id"] = prior_proof_id
        entry["cleared_unsafe_skips"] = clear_unsafe_skips
        # Nothing is written before the scan has ended, the unseal steps included, so
        # capsule.yaml is scanned as they will leave it.
        unfinished = not sealed and has_unfinished_unseal(capsule_dir)
        manifest = manifest_after_unseal(capsule_dir) if sealed or unfinished else None

        try:
            with StagedRedaction(capsule_dir) as staged, contextlib.ExitStack() as held:
                scanner = SecretScannerV0(
                    capsule_dir=capsule_dir,
                    run_id=run_id,
                    strategy_overrides=overrides or None,
                    staged=staged,
                    as_written=None if manifest is None else {"capsule.yaml": manifest},
                )
                with time_limit(limit):
                    proof = scanner.scan_and_redact()
                # The scan can be long: a hold or a writer may have come since. Holds
                # are kept out from here until the copies are cleared.
                _keep_holds_out(held, capsule_dir)
                staged.check_unchanged()
                # A mark made during the scan is not in the proof about to be written.
                if _proof_as_it_is(proof_path) != proof_before:
                    raise CapsuleChangedError(
                        "the capsule's redaction proof changed while it was scanned"
                    )
                if not sealed and is_sealed(capsule_dir):
                    raise CapsuleChangedError("the capsule was sealed while it was scanned")
                if prior_unsafe_skips:
                    proof["unsafe_skips"] = prior_unsafe_skips
                proof = recompute_chain_hash(proof)
                redacted = sorted({str(f["target_ref"]) for f in proof["findings"]})
                entry["findings"] = len(proof["findings"])

                # The first write to the capsule is here or below.
                if sealed:
                    assert rationale is not None  # guarded above
                    entry["seal_moved_to"] = _unseal(capsule_dir, rationale).seal_moved_to
                else:
                    _finish_unseal(capsule_dir)
                # The databases are cleared after the lock is released and the files
                # are listed again: a registry writer may be waiting for the lock, and
                # the search index has to see capsule.yaml as it is left.
                writing = failed = False
                try:
                    # Held until the files are listed again, so no writer of ours comes
                    # between.
                    with relist_lock(capsule_dir):
                        with _writes(seal_removed=sealed or unfinished):
                            # A staged capsule.yaml must not replace other bytes than it
                            # was made of.
                            if manifest is not None and manifest != read_capsule_file(
                                capsule_dir, "capsule.yaml", operation="nova redact"
                            ):
                                raise OSError(
                                    "capsule.yaml is not as the unseal was to leave it"
                                )
                            # Named only now: a refused redaction has rewritten none.
                            entry["redacted_files"] = redacted[:_MAX_FILES_IN_ENTRY]
                            entry["redacted_files_count"] = len(redacted)
                            # Asked before the writes: only a file that is as listed now,
                            # or differs as an earlier redaction recorded, is listed again.
                            listed = matching_entries(
                                capsule_dir,
                                [*staged.refs, proof_path.name, "model-calls.jsonl"],
                            )
                            accepted = explained_by_redaction(capsule_dir, earlier_proof)
                            moved = moved_by_redaction(capsule_dir, earlier_proof)
                            writing = True
                            staged.commit(operation="nova redact")
                            # A stored media blob is named by its bytes: a rewritten
                            # one moves, and what refers to it follows.
                            proof, new_blobs = settle_redacted_media(
                                capsule_dir,
                                SecretScannerV0(
                                    capsule_dir=capsule_dir,
                                    run_id=run_id,
                                    strategy_overrides=overrides or None,
                                ),
                                proof,
                            )
                            proof = carried_forward(
                                proof, earlier_proof, accepted | dict.fromkeys(moved, "")
                            )
                            _write_proof(proof_path, proof)
                        _relist_and_say(
                            capsule_dir, listed | accepted, entry, created=new_blobs + moved
                        )
                        _say_accepted(
                            [*accepted, *moved], earlier_proof, entry,
                            skips_dropped=clear_unsafe_skips,
                        )
                except BaseException:
                    failed = True
                    raise
                finally:
                    # Also when the writes stop part way or the files cannot be listed:
                    # what was rewritten is taken out of the search index and cache too.
                    if writing:
                        copies_left = _clear_copies(
                            lambda: forget_redacted_text(capsule_dir, run_id), entry
                        )
                        # Said before the audit entry is written: a log that cannot
                        # take it ends the command there.
                        _say_copies_left(copies_left, redacted=not failed)
        except RedactionTimeLimitError as exc:
            entry["refused"] = f"time limit of {exc.seconds} s; nothing was redacted"
            console.print(
                f"[red]✗[/red] time limit of {escape(exc.seconds)} s reached: nothing was "
                "redacted or rewritten. The capsule is as it was, so treat it as not "
                "redacted. To allow more time, pass --time-limit or set "
                f"{escape(ENV_TIME_LIMIT)} (at most {escape(MAX_TIME_LIMIT_SECONDS)}).",
                soft_wrap=True,
            )
            raise typer.Exit(code=2) from None
        except UnreadableFolderError as exc:
            entry["refused"] = f"{exc}; nothing was redacted"
            console.print(
                f"[red]✗[/red] {escape(str(exc))}: nothing was redacted or rewritten. "
                "Make the folder readable and run `nova redact` again.",
                soft_wrap=True,
            )
            raise typer.Exit(code=2) from None
        except CapsuleChangedError as exc:
            entry["refused"] = f"{exc}; nothing was redacted"
            console.print(
                f"[red]✗[/red] {escape(str(exc))}: nothing was redacted or rewritten. "
                "Run it again when nothing else writes to the capsule.",
                soft_wrap=True,
            )
            raise typer.Exit(code=2) from None
    total = proof["findings_count"]["total"]
    skip_count = len(proof.get("unsafe_skips", []))
    console.print(
        f"[green]✓[/green] re-redacted {escape(capsule_dir.name)}: "
        f"{escape(total)} findings, {escape(skip_count)} unsafe_skips"
    )
    if copies_left:
        raise typer.Exit(code=1)
