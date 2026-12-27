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
"""CLI commands for the GDPR Art.17 per-subject DEK lifecycle (cap-001, ADR-0069).

Status — experimental (ADR-0314). ``nova pii erase`` destroys a data subject's
AES-256-GCM DEK. PII captured with ``nova capture --pii-subject <id>`` is encrypted
under that DEK, so after erasure it is unreadable. The Python reader in
:mod:`novafabric.pii.envelope` renders it as ``[erased]``; ``nova diff``, ``nova search``,
the API and the dashboard display the stored ``[NFPII:v1:…]`` token unchanged. PII
in capsules captured without --pii-subject is not encrypted; erasure does not touch
it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from novafabric import _paths as _nf_paths
from novafabric._safe_path import in_store_tombstones
from novafabric.cli._capsule_check import require_readable_capsule
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path
from novafabric.cli.pii_dek_rows import app as dek_rows_app
from novafabric.cli.pii_erasure_queue import app as erasure_queue_app
from novafabric.pii.dek import (
    KEY_TEXT_NOTICE,
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
    ErasureReceipt,
    open_dek_store,
    unreadable_keys_notice,
)
from novafabric.pii.erasure_audit import (
    NoteErasure,
    audit_erasure,
    drop_erasure_note,
    settle_erasure_notes,
)
from novafabric.pii.status import PIIStatusError, build_pii_status, with_not_erased

console = Console(emoji=False)
#: Human-readable lines go to stderr: stdout is the receipt JSON when no --output.
err_console = Console(emoji=False, stderr=True)

#: ``nova pii erase`` exit code when a legal hold kept the DEK (GDPR Art.17(3)(e)):
#: the request was valid but nothing was erased. Distinct from 1 (failure) and from
#: typer's 2 (usage).
EXIT_HELD = 3

app = typer.Typer(
    help=(
        "GDPR Art.17 crypto-shredding — experimental: erasure makes PII unreadable "
        "only in capsules captured with --pii-subject (ADR-0314)."
    ),
    no_args_is_help=True,
)
app.add_typer(erasure_queue_app, name="erasure-queue")
app.add_typer(dek_rows_app, name="dek-rows")


def _find_capsule_ids_for_subject(subject_id: str, capsule_dir: Path) -> list[str] | None:
    """Capsule ids whose redaction manifest references *subject_id*; None without a pepper.

    A manifest stores only the subject's HMAC keyed by ``NOVA_PII_PEPPER``, so the
    match needs the pepper. Without it the subject's capsules cannot be identified
    and none is claimed (review cli-b-09: every capsule with a manifest was listed as
    "affected", other subjects' included). Manifests are read without following a
    link.
    """
    from novafabric._capsule_fs import read_capsule_member_or_none
    from novafabric.pii.erasure_audit import subject_audit_ref

    ref = subject_audit_ref(subject_id)
    if ref is None:
        return None
    capsule_ids: list[str] = []
    if not capsule_dir.is_dir():
        return capsule_ids
    for manifest_path in sorted(capsule_dir.rglob("redaction_manifest.json")):
        if in_store_tombstones(manifest_path.relative_to(capsule_dir)):
            continue
        try:
            text = read_capsule_member_or_none(manifest_path, operation="nova pii erase")
            data = json.loads(text) if text else None
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            continue
        if any(
            isinstance(e, dict) and e.get("subject_id_hmac") == ref for e in data["entries"]
        ):
            capsule_ids.append(str(data.get("capsule_id") or manifest_path.parent.name))
    return capsule_ids


@app.command("erase")
def erase_cmd(
    subject_id: str = typer.Argument(
        ...,
        help="Data subject identifier whose DEK should be destroyed.",
    ),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--capsule-dir",
        exists=False,
        file_okay=False,
        dir_okay=True,
        help=(
            "Directory to scan for redaction_manifest.json files associated "
            "with the data subject. Defaults to where `nova capture` writes: "
            "$NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules/ "
            "(~/.novafabric/capsules/ when NOVAFABRIC_HOME is unset)."
        ),
    ),
    retention_months: Optional[int] = typer.Option(  # noqa: UP007
        None,
        "--retention-months",
        min=0,
        help=(
            "Minimum Art.17(3)(b) retention window in months "
            "Default: NOVA_AI_ACT_RETENTION_MONTHS, else 6, the AI Act's log floor "
            "(Art. 19(1) / Art. 26(6)). A provider may pass 120 to match the "
            "Art. 18(1) documentation period, which is not a log-retention duty."
        ),
    ),
    output: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--output",
        "-o",
        help=(
            "Path to write the ErasureReceipt or ErasureDeferredReceipt JSON. "
            "Defaults to stdout."
        ),
    ),
) -> None:
    """Destroy the AES-256-GCM DEK for a data subject (experimental, ADR-0314).

    Overwrites then deletes the per-subject Data Encryption Key from dek.db, and
    first rewrites that file, so no older copy of the key stays in its free space.
    When that is not possible (the file is in use, the disk is full), the key is kept.
    PII captured with `nova capture --pii-subject <id>` is encrypted under this
    DEK and becomes unreadable. Only the Python reader novafabric.pii.envelope
    renders it as the placeholder 'erased'; nova diff, nova search, the API and
    the dashboard print the stored NFPII token, which can no longer be opened. PII in
    capsules captured without --pii-subject is not encrypted and stays readable.
    WORM storage and NovaSeal manifest chains are not modified.

    While the newest capsule that uses the DEK is within the Art.17(3)(b) retention
    window (--retention-months), an ErasureDeferredReceipt is written instead (exit 0).
    So is one when that cannot be established: a capsule cannot be read or found, or
    a DEK of an earlier release has no capsule that can be found. The receipt says why.
    0 months means that no window applies.

    Legal holds win (GDPR Art.17(3)(e)): while any legal hold is active
    (`nova hold create` or POST /api/holds, any registry), the DEK is kept and an
    ErasureHeldReceipt names the holds and the held capsules; exit 3. One DEK
    protects all of a subject's capsules and holds are registry-global, so
    nothing is erased while a hold is active. A retention binding with legal_hold: true
    keeps the key too, while a capsule it matches carries the subject, or may. There is no
    override. Every
    outcome is appended to the audit log as an erasure.request event
    (subject hash only).

    Exit codes: 0 = erased or deferred; 1 = failure (no DEK, store error, or
    the outcome's receipt or audit event could not be written -- the receipt
    then goes to stdout and the error names which record is missing);
    3 = held by a legal hold (nothing erased).

    Scope: single data subject.

    \b
    Examples:
      nova pii erase user@example.com
      nova pii erase user@example.com --output receipt.json
      nova pii erase user@example.com --retention-months 120 --output receipt.json
      NOVAFABRIC_HOME=/srv/nova nova pii erase user@example.com
    """
    require_local_path(capsule_dir, "--capsule-dir")
    # Resolve capsule directory: flag > NOVAFABRIC_CAPSULE_DIR > <home>/capsules.
    nova_home = _nf_paths.nova_home()
    if capsule_dir is None:
        capsule_dir = _nf_paths.capsule_dir_for_home(nova_home)

    from novafabric.retention.holds import HoldLocations

    # Before the scan below, which can take long: storage lost meanwhile must refuse.
    locations = HoldLocations(capsule_dir)

    # Find capsule IDs associated with this subject (needs the HMAC pepper).
    found = _find_capsule_ids_for_subject(subject_id, capsule_dir)
    if found is None:
        err_console.print(
            "[yellow]⚠[/yellow] NOVA_PII_PEPPER is not set: the capsules holding this "
            "subject's data cannot be identified, so the receipt lists none. Erasure "
            "still makes the PII captured with --pii-subject under this subject's DEK "
            "unreadable in every capsule.",
            soft_wrap=True,
        )
    capsule_ids = found or []

    # An earlier erasure that was cut off goes on record first.
    settle_erasure_notes(nova_home)

    # Open DEK store and perform erasure.
    try:
        dek_store = open_dek_store(nova_home)
    except Exception as exc:
        err_console.print(f"[red]✗[/red] Failed to open DEK store: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    from novafabric.pii.erasure_queue import (
        retention_months_from_env,
        retention_window_notice,
    )

    from_option = retention_months is not None
    if retention_months is None:
        try:
            retention_months = retention_months_from_env()
        except ValueError as exc:
            dek_store.close()
            err_console.print(f"[red]✗[/red] {escape(str(exc))}")
            raise typer.Exit(code=1) from exc
    typer.echo(retention_window_notice(retention_months, from_option=from_option), err=True)

    noted = NoteErasure(actor="cli-user", via="nova pii erase")
    try:
        result = dek_store.erase_subject(
            subject_id=subject_id,
            capsule_ids=capsule_ids,
            retention_months=retention_months,
            hold_roots=locations,
            before_destroy=noted,
        )
    except KeyError as exc:
        err_console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc
    except Exception as exc:
        err_console.print(f"[red]✗[/red] Erasure failed: {escape(exc)}")
        raise typer.Exit(code=1) from exc
    finally:
        dek_store.close()

    receipt_json = result.model_dump_json(indent=2)
    left: list[str] = []
    if isinstance(result, ErasureReceipt):
        from novafabric.retention.derived import not_erased

        # Destroying the key removes nothing from these stores.
        left = not_erased()
        if left:
            receipt_json = json.dumps(
                {**result.model_dump(mode="json"), "not_erased": left}, indent=2
            )

    # The DEK state has already changed (or been decided) and cannot be undone, so
    # neither record may be lost to the other's failure: a receipt that cannot be
    # written to --output goes to stdout instead, and the audit event is attempted
    # either way. Either failure exits 1 after both were tried, never a traceback.
    receipt_error: OSError | None = None
    if output is not None:
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(receipt_json, encoding="utf-8")
        except OSError as exc:
            receipt_error = exc
    audit_error: Exception | None = None
    try:
        audit_erasure(
            subject_id, result, actor="cli-user", via="nova pii erase", record_id=noted.record_id
        )
    except Exception as exc:  # noqa: BLE001 — the erasure itself cannot be undone
        audit_error = exc
    else:
        drop_erasure_note(nova_home, noted.record_id)

    if isinstance(result, ErasureReceipt):
        err_console.print(
            f"[green]✓[/green] DEK destroyed for subject_id={subject_id!r} "
            f"({len(result.capsule_ids_affected)} capsule(s) affected). "
            f"method={result.method}"
        )
        if result.unreadable_keys:
            err_console.print(
                f"[yellow]⚠[/yellow] {escape(unreadable_keys_notice(result.unreadable_keys))}.",
                highlight=False, soft_wrap=True,
            )
        if result.key_copies_may_remain:
            from novafabric.pii.dek.row_copies import row_copies_notice

            err_console.print(
                f"[yellow]⚠[/yellow] {escape(row_copies_notice(result.key_copies_may_remain))}.",
                highlight=False, soft_wrap=True,
            )
        if result.key_text_may_remain:
            err_console.print(
                f"[yellow]⚠[/yellow] {escape(KEY_TEXT_NOTICE)}.", highlight=False, soft_wrap=True
            )
        if left:
            err_console.print(
                f"[yellow]⚠[/yellow] Erasure is incomplete: copies may remain in "
                f"{escape(', '.join(left))}. "
                "Only PII captured with --pii-subject is unreadable there.",
                soft_wrap=True,
            )
    elif isinstance(result, ErasureDeferredReceipt):
        err_console.print(
            f"[yellow]⚠[/yellow] Erasure deferred for subject_id={subject_id!r}. "
            f"Earliest erasure: {result.earliest_erasure_at.isoformat()} "
            f"(retention_months={retention_months})"
        )
        err_console.print(escape(result.reason), highlight=False, soft_wrap=True)
    elif isinstance(result, ErasureHeldReceipt):
        hold_ids = ", ".join(h.hold_id for h in result.holds)
        err_console.print(
            f"[yellow]⚠[/yellow] Erasure held for subject_id={subject_id!r}: active legal "
            f"hold(s) {hold_ids}. The DEK was NOT destroyed; "
            f"{len(result.held_capsules)} capsule(s) held (GDPR Art.17(3)(e)). "
            "Repeat after the holds are released.",
            soft_wrap=True,
        )

    if output is None or receipt_error is not None:
        sys.stdout.write(receipt_json + "\n")
    if receipt_error is not None:
        err_console.print(
            f"[red]✗[/red] The receipt could not be written to {escape(str(output))}: "
            f"{escape(str(receipt_error))}. It was written to stdout instead; keep it.",
            soft_wrap=True,
        )
    if audit_error is not None:
        kept = (
            "dek.db keeps a note of it until the next erasure or `nova retention apply` "
            "writes the event"
            if isinstance(result, ErasureReceipt)
            else "the receipt is its only record"
        )
        err_console.print(
            "[red]✗[/red] The erasure.request audit event could not be appended: "
            f"{escape(str(audit_error))}. The outcome above stands; {escape(kept)}.",
            soft_wrap=True,
        )
    if receipt_error is not None or audit_error is not None:
        raise typer.Exit(code=1)
    if isinstance(result, ErasureHeldReceipt):
        raise typer.Exit(code=EXIT_HELD)


_DEK_STATE_STYLE = {"active": "green", "erased": "red", "unknown": "yellow"}


@app.command("status")
def status_cmd(
    capsule: str = typer.Argument(
        ...,
        help="Capsule ID or path to a capsule directory.",
    ),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--capsule-dir",
        exists=False,
        file_okay=False,
        dir_okay=True,
        help=(
            "Directory scanned for the capsule's redaction_manifest.json when a "
            "bare capsule ID is given. Defaults to where `nova capture` writes: "
            "$NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules/ "
            "(~/.novafabric/capsules/ when NOVAFABRIC_HOME is unset)."
        ),
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the status report as JSON instead of human-readable text.",
    ),
) -> None:
    """Show PII encryption/erasure status for a capsule (read-only, ADR-0069).

    Reports which fields are encrypted (from the capsule's redaction
    manifest), which subjects have active DEKs, and which have been
    crypto-shredded — correlated against $NOVAFABRIC_HOME/dek.db.
    Subjects appear only as HMACs; no key material or plaintext PII is shown.

    Requires NOVA_PII_PEPPER to correlate subjects to DEKs; without it,
    per-subject DEK state is reported as 'unknown'. Never creates or
    modifies dek.db. Local-first: no server required.

    Scope: single capsule.

    \b
    Examples:
      nova pii status 01HXAMPLECAPSULEID
      nova pii status .novafabric/runs/01HX.../
      nova pii status 01HXAMPLECAPSULEID --json
      NOVA_PII_PEPPER=secret nova pii status 01HXAMPLECAPSULEID
    """
    require_local_path(capsule_dir, "--capsule-dir")
    try:
        report = build_pii_status(capsule, capsule_dir=capsule_dir)
    except PIIStatusError as exc:
        console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc

    if report.capsule_dir:
        require_readable_capsule(
            Path(report.capsule_dir), "nova pii status", manifest_optional=True
        )

    report = with_not_erased(report)

    if json_output:
        unset = {"not_erased"} if report.not_erased is None else None
        sys.stdout.write(report.model_dump_json(indent=2, exclude=unset) + "\n")
        return

    console.print(f"[bold]Capsule:[/bold] {report.capsule_id}")
    if report.capsule_dir:
        console.print(f"  dir: {report.capsule_dir}", markup=False, highlight=False)
    if report.manifest_present:
        console.print(
            f"  manifest: present — {report.encrypted_field_count} encrypted PII field(s)"
        )
    else:
        console.print("  manifest: not found — no PII fields recorded for this capsule")
    dek_store_state = "present" if report.dek_store_present else "absent"
    console.print(
        f"  DEK store: {report.dek_store_path} ({dek_store_state})",
        markup=False,
        highlight=False,
    )
    if not report.pepper_available:
        console.print(
            "  [yellow]⚠[/yellow] NOVA_PII_PEPPER not set — "
            "per-subject DEK state is 'unknown'"
        )

    if report.subjects:
        console.print("[bold]Subjects:[/bold]")
        for subject in report.subjects:
            style = _DEK_STATE_STYLE[subject.dek_state]
            created = (
                f" (DEK created {subject.dek_created_at.isoformat()})"
                if subject.dek_created_at is not None
                else ""
            )
            rules = escape(", ".join(subject.detection_rule_ids))
            console.print(
                f"  {escape(subject.subject_id_hmac[:23])}… — "
                f"[{style}]{subject.dek_state}[/{style}]{created} — "
                f"{subject.field_count} field(s): {rules}",
                highlight=False,
            )
    if report.not_erased:
        console.print(
            f"Erasure is incomplete: copies may remain in {', '.join(report.not_erased)}.",
            markup=False, highlight=False, soft_wrap=True,
        )
    if report.fields:
        console.print("[bold]Encrypted fields:[/bold]")
        for field in report.fields:
            console.print(
                f"  {field.field_path} — {field.detection_rule_id} "
                f"(redacted {field.redacted_at_utc})",
                markup=False,
                highlight=False,
            )
