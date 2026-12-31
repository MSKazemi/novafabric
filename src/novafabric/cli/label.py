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

"""``nova label`` — deployment labels over the registry (ADR-0113/0114, experimental).

A deployment label is a mutable named pointer (``production``, ``staging``,
custom) from an asset name to one immutable registry version. Moves are
append-only audit rows; ``latest`` is auto-maintained and read-only. At
capture time a ``<type>:<name>@<label>`` reference is frozen to the concrete
version + content hash, so capsules record the resolved pin, never the label.

**Protected labels (ADR-0114):** ``nova label protect`` marks a label as
requiring maker-checker approval. A protected label refuses direct ``set``;
instead ``propose-move`` (maker) creates an Ed25519-signed pending move and
``approve-move`` (a *distinct* checker principal) applies it. Both sign with an
**existing** keyring key (``nova promote keygen``) that the ADR-0312 signer trust
list binds to the identity (``proposer`` / ``approver`` roles); no key is ever
created on this path, and self-approval is refused by bound identity and key
fingerprint.

**Relaxing a protection is maker-checker too (ADR-0114 Amendment 2):**
``--unprotect``, fewer ``--required-approvals`` or a different ``--policy-ref`` on
a protected label does not apply; ``nova label protect`` records a signed pending
*protection change* instead, which ``approve-move`` applies once as many distinct
checkers approve as the protection in force requires. Raising protection is
single-actor.

Exit codes for propose-move / approve-move / a relaxing protect, consistent with
``nova promote``: 1 = usage / state error, missing keyring key, or self-approval;
3 = maker-side trust-list or signature failure; 4 = checker-side trust-list or
signature failure.
"""

from __future__ import annotations

import getpass
import json
from typing import Annotated, Any, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._command_line import nova_command
from novafabric.cli._markup import safe as escape

console = Console(emoji=False)
# Errors go to stderr, so that ``--json`` output on stdout stays parseable.
err_console = Console(emoji=False, stderr=True)

label_app = typer.Typer(
    name="label",
    help=(
        "Deployment labels: set, get, list, history + protected-label "
        "maker-checker: protect, propose-move, approve-move, status "
        "(experimental, ADR-0113/0114)."
    ),
    no_args_is_help=True,
)


#: Exit codes shared with ``nova promote`` (ADR-0312): 3 = maker side, 4 = checker side.
EXIT_PROPOSAL_SIGNATURE = 3
EXIT_APPROVAL_SIGNATURE = 4

_SIGNER_IDENTITY_HELP = (
    "{role} identity. It must name an existing keyring key (create one with "
    "`nova promote keygen --identity NAME`; none is created here) that the signer "
    "trust list ($NOVAFABRIC_PROMOTE_SIGNERS, default "
    "$NOVAFABRIC_HOME/promote-signers.yaml) binds to this identity with the "
    "'{trust_role}' role. Defaults to the OS user."
)


def _exit_for_signer_error(exc: Exception) -> typer.Exit:
    """Print a maker-checker trust failure and map it to the ``nova promote`` exit code."""
    from novafabric.registry.signers import SignerVerificationError  # noqa: PLC0415

    err_console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
    if isinstance(exc, SignerVerificationError) and exc.party == "approver":
        return typer.Exit(code=EXIT_APPROVAL_SIGNATURE)
    if isinstance(exc, SignerVerificationError) and exc.party == "proposer":
        return typer.Exit(code=EXIT_PROPOSAL_SIGNATURE)
    return typer.Exit(code=1)


def _parse_asset(asset: str) -> tuple[Optional[str], str]:
    """Split ``[<asset_type>:]<asset_name>`` into ``(asset_type, asset_name)``."""
    from novafabric.registry.labels import split_asset

    try:
        return split_asset(asset)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="asset") from None


def _short_hash(content_hash: Optional[str]) -> str:
    if not content_hash:
        return "-"
    return content_hash.removeprefix("sha256:")[:12] + "…"


def _archived_suffix(status: Any) -> str:
    """What to print after a version a label points at, when it is archived."""
    return " (archived)" if status == "archived" else ""


def _pointer_line(record: dict[str, Any]) -> str:
    """One label pointer as Rich markup; stored values are escaped."""
    suffix = "  (auto)" if record.get("auto") else ""
    if record.get("registered") is False:
        suffix += "  (unregistered: does not resolve)"
    if archived := _archived_suffix(record.get("target_status")):
        suffix += f" {escape(archived)}"
    return (
        f"{escape(str(record['label']))} → {escape(str(record['target_version']))}  "
        f"({escape(_short_hash(record['content_hash']))}){suffix}"
    )


def _describe_change(change: dict[str, Any]) -> str:
    """A protection change as Rich markup; the stored policy path is escaped."""
    if not change["protected"]:
        return "unprotect"
    text = f"required approvals {change['base_required_approvals']} → " + str(
        change["required_approvals"]
    )
    if change.get("policy_ref"):
        text += f", policy {escape(str(change['policy_ref']))}"
    else:
        text += ", built-in default policy"
    return text


@label_app.command("set")
def label_set_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>, e.g. prompt:triage.")
    ],
    label: Annotated[
        str, typer.Argument(help="Label name (lowercase; 'latest' is reserved).")
    ],
    version: Annotated[
        str, typer.Argument(help="Existing immutable registry version to point at.")
    ],
    reason: Annotated[
        Optional[str],
        typer.Option("--reason", "-r", help="Free-text note recorded on the move."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the move record as JSON.")
    ] = False,
) -> None:
    """Point a label at a version, appending an audit row (experimental, ADR-0113).

    Fail-closed: the target version must exist; 'latest' is never settable.
    Re-pointing a label at its current target is a no-op (no row written).

    Scope: one label on one asset.

    \b
    Examples:
      nova label set prompt:triage production 4
      nova label set prompt:triage production 3 --reason "rollback: v4 regressed"
    """
    from novafabric.registry.labels import LabelError, set_label, version_status

    asset_type, asset_name = _parse_asset(asset)
    try:
        record, moved = set_label(
            asset_name,
            label,
            version,
            asset_type=asset_type,
            reason=reason,
        )
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(json.dumps(record, indent=2, ensure_ascii=False))
        return
    archived = _archived_suffix(version_status(asset_name, record["target_version"]))
    if not moved:
        console.print(
            f"[yellow]=[/yellow] '{escape(label)}' already points at "
            f"{escape(str(record['target_version']))}"
            f"{escape(archived)} — no move recorded."
        )
        return
    previous = record["previous_version"] or "(unset)"
    console.print(
        f"[green]✓[/green] moved {escape(label)}: {escape(str(previous))} → "
        f"{escape(str(record['target_version']))}"
        f"{escape(archived)}  "
        f"(moved_by={escape(str(record['moved_by']))}, at {escape(record['moved_at'])})"
    )


@label_app.command("get")
def label_get_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>.")
    ],
    label: Annotated[str, typer.Argument(help="Label name to resolve.")],
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the current-pointer record as JSON.")
    ] = False,
) -> None:
    """Resolve a label to its current version + content hash.

    Scope: one label on one asset.

    \b
    Examples:
      nova label get prompt:triage production
      nova label get prompt:triage latest --json
    """
    from novafabric.registry.labels import LabelError, get_label

    asset_type, asset_name = _parse_asset(asset)
    try:
        record = get_label(asset_name, label, asset_type=asset_type)
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(json.dumps(record, indent=2, ensure_ascii=False))
        return
    console.print(_pointer_line(record))


@label_app.command("list")
def label_list_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>.")
    ],
    json_output: Annotated[
        bool, typer.Option("--json", help="Print all current pointers as JSON.")
    ] = False,
) -> None:
    """List all labels on an asset and their current targets.

    Scope: one asset, all labels (auto 'latest' included).

    \b
    Examples:
      nova label list prompt:triage
    """
    from novafabric.registry.labels import list_labels

    asset_type, asset_name = _parse_asset(asset)
    records = list_labels(asset_name, asset_type=asset_type)
    if json_output:
        typer.echo(json.dumps(records, indent=2, ensure_ascii=False))
        return
    if not records:
        console.print(f"No versions or labels found for '{escape(asset_name)}'.")
        return
    # Table cells and titles are Rich markup: every stored value is escaped, so a
    # bracket in a version or a principal name prints as written, never as a style
    # or a MarkupError.
    table = Table(title=f"Labels on '{escape(asset_name)}'")
    table.add_column("Label", style="cyan")
    table.add_column("Target", justify="right")
    table.add_column("Content hash")
    table.add_column("Moved at")
    table.add_column("Moved by")
    for r in records:
        table.add_row(
            escape(str(r["label"])) + (" (auto)" if r.get("auto") else ""),
            escape(str(r["target_version"]))
            + ("" if r["registered"] else " (unregistered)")
            + _archived_suffix(r.get("target_status")),
            escape(_short_hash(r["content_hash"])),
            escape(str(r["moved_at"])[:19]),
            escape(str(r["moved_by"])),
        )
    console.print(table)


@label_app.command("history")
def label_history_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>.")
    ],
    label: Annotated[
        Optional[str],
        typer.Argument(help="Optional label name — restrict the log to one label."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the full move log as JSON.")
    ] = False,
) -> None:
    """The append-only label-move audit log (newest first).

    Scope: one asset (optionally one label), all moves.

    \b
    Examples:
      nova label history prompt:triage
      nova label history prompt:triage production --json
    """
    from novafabric.registry.labels import LabelError, label_history

    asset_type, asset_name = _parse_asset(asset)
    del asset_type  # history is keyed by asset_name; type shown per row
    try:
        records = label_history(asset_name, label)
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(json.dumps(records, indent=2, ensure_ascii=False))
        return
    if not records:
        console.print(f"No label moves recorded for '{escape(asset_name)}'.")
        return
    scope = f"'{escape(asset_name)}'" + (f" label '{escape(label)}'" if label else "")
    table = Table(title=f"Label history of {scope}")
    table.add_column("Moved at")
    table.add_column("Label", style="cyan")
    table.add_column("Move", justify="right")
    table.add_column("Moved by")
    table.add_column("Reason")
    for r in records:
        previous = r["previous_version"] or "(unset)"
        # The reason is free text another principal wrote: escaped, so a stray
        # "[/]" cannot crash the audit view and "[conceal]" cannot hide part of it.
        table.add_row(
            escape(str(r["moved_at"])[:19]),
            escape(str(r["label"])),
            f"{escape(str(previous))} → {escape(str(r['target_version']))}",
            escape(str(r["moved_by"])),
            escape(str(r["reason"] or "")),
        )
    console.print(table)


# ---------------------------------------------------------------------------
# Protected labels — maker-checker (ADR-0114, experimental)
# ---------------------------------------------------------------------------


@label_app.command("protect")
def label_protect_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>.")
    ],
    label: Annotated[
        str, typer.Argument(help="Label to protect (lowercase; 'latest' is reserved).")
    ],
    required_approvals: Annotated[
        int,
        typer.Option(
            "--required-approvals",
            "-n",
            min=1,
            help="Distinct checker approvals required before a move applies.",
        ),
    ] = 1,
    policy_ref: Annotated[
        Optional[str],
        typer.Option(
            "--policy-ref",
            help=(
                "Path of a Rego policy (ADR-0019) that must allow the move. A "
                "relative path is stored as absolute; an empty value is refused. "
                "Absent = built-in default (distinct-approver invariants)."
            ),
        ),
    ] = None,
    note: Annotated[
        Optional[str],
        typer.Option("--note", help="Free-text rationale recorded on the config."),
    ] = None,
    unprotect: Annotated[
        bool,
        typer.Option(
            "--unprotect",
            help=(
                "Revert the label to free ADR-0113 behaviour. On a protected label "
                "this is proposed, not applied: it needs maker-checker approval."
            ),
        ),
    ] = False,
    identity: Annotated[
        str,
        typer.Option(
            "--identity",
            help=(
                "Maker identity for a relaxation (--unprotect, fewer approvals, or a "
                "different --policy-ref on a protected label). "
                + _SIGNER_IDENTITY_HELP.format(role="Proposer", trust_role="proposer")
            ),
        ),
    ] = "",
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the protection config as JSON.")
    ] = False,
) -> None:
    """Mark a label protected — its moves then require maker-checker approval.

    Protecting an already-assigned label does not move it; it only governs
    future moves (experimental, ADR-0114). Protecting, raising
    --required-approvals or adding a --policy-ref applies at once.

    Relaxing an active protection (--unprotect, fewer approvals, or a different
    or removed --policy-ref) is maker-checker, like a move: this command records
    a signed pending protection change (the --identity key must be bound with the
    'proposer' role in the signer trust list; exit 3 otherwise) and nothing
    changes until as many distinct checkers as the protection requires approve it
    with 'nova label approve-move <asset> <label> <change-id>'.

    Scope: one label on one asset.

    \b
    Examples:
      nova label protect prompt:triage production
      nova label protect prompt:triage production --required-approvals 2
      nova label protect prompt:triage production --unprotect --identity alice
    """
    from novafabric.registry.labels import LabelError
    from novafabric.registry.protected_labels import (
        ProtectionRelaxationRequiresApprovalError,
        propose_protection_change,
        protect_label,
    )
    from novafabric.registry.signers import SignerVerificationError
    from novafabric.trust.keyring import KeyNotFoundError

    asset_type, asset_name = _parse_asset(asset)
    del asset_type  # protection is keyed by asset_name
    try:
        record = protect_label(
            asset_name,
            label,
            protected=not unprotect,
            required_approvals=required_approvals,
            policy_ref=policy_ref,
            note=note,
        )
    except ProtectionRelaxationRequiresApprovalError:
        try:
            change = propose_protection_change(
                asset_name,
                label,
                protected=not unprotect,
                required_approvals=required_approvals,
                policy_ref=policy_ref,
                note=note,
                identity=identity or getpass.getuser(),
            )
        except (LabelError, ValueError) as exc:
            err_console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
            raise typer.Exit(code=1) from None
        except (SignerVerificationError, KeyNotFoundError) as exc:
            err_console.print(
                f"[red]'{escape(label)}' on '{escape(asset_name)}' is protected: "
                "removing or weakening the protection is maker-checker (ADR-0114), "
                "and the proposal could not be signed by a trusted maker.[/red]",
                soft_wrap=True,
            )
            raise _exit_for_signer_error(exc) from None
        if json_output:
            typer.echo(json.dumps(change, indent=2, ensure_ascii=False))
            return
        approve = nova_command("nova label approve-move", asset, label, str(change["change_id"]))
        console.print(
            f"[yellow]…[/yellow] proposed protection change {escape(change['change_id'])} on "
            f"'{escape(label)}' ({_describe_change(change)}); "
            f"proposed_by={escape(str(change['proposed_by']))}.\n"
            f"  The label stays protected until {escape(change['base_required_approvals'])} "
            "distinct checker(s) approve (maker-checker, ADR-0114): run "
            f"[bold]{escape(approve)}[/bold] "
            "as a different identity.",
            soft_wrap=True,
        )
        return
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(json.dumps(record, indent=2, ensure_ascii=False))
        return
    if record["protected"]:
        console.print(
            f"[green]✓[/green] '{escape(label)}' on '{escape(asset_name)}' is now protected "
            f"(required approvals: {escape(record['required_approvals'])}). Moves need "
            "'nova label propose-move' + 'nova label approve-move' by a "
            "second principal."
        )
    else:
        console.print(
            f"[yellow]✓[/yellow] '{escape(label)}' on '{escape(asset_name)}' is free again — "
            "'nova label set' applies immediately (ADR-0113)."
        )


@label_app.command("propose-move")
def label_propose_move_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>.")
    ],
    label: Annotated[str, typer.Argument(help="Protected label to move.")],
    to: Annotated[
        str,
        typer.Option("--to", help="Existing immutable registry version to move to."),
    ],
    reason: Annotated[
        Optional[str],
        typer.Option("--reason", "-r", help="Maker's stated reason for the move."),
    ] = None,
    identity: Annotated[
        str,
        typer.Option(
            "--identity",
            help=_SIGNER_IDENTITY_HELP.format(role="Proposer", trust_role="proposer"),
        ),
    ] = "",
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the pending-move record as JSON.")
    ] = False,
) -> None:
    """Propose a protected-label move (maker step) — the label does NOT move yet.

    Creates an Ed25519-signed pending move. A different principal must
    approve it with 'nova label approve-move' (experimental, ADR-0114).
    The signing key must already exist and be bound to --identity with the
    'proposer' role in the signer trust list (ADR-0312); exit 3 otherwise.

    Scope: one label on one asset; at most one pending move per label.

    \b
    Examples:
      nova label propose-move prompt:triage production --to 8 --reason "v8 passed the eval gate"
    """
    from novafabric.registry.labels import LabelError, version_status
    from novafabric.registry.protected_labels import propose_move
    from novafabric.registry.signers import SignerVerificationError
    from novafabric.trust.keyring import KeyNotFoundError

    asset_type, asset_name = _parse_asset(asset)
    try:
        record = propose_move(
            asset_name,
            label,
            to,
            asset_type=asset_type,
            reason=reason,
            identity=identity or getpass.getuser(),
        )
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    except (SignerVerificationError, KeyNotFoundError) as exc:
        raise _exit_for_signer_error(exc) from None

    if json_output:
        typer.echo(json.dumps(record, indent=2, ensure_ascii=False))
        return
    previous = record["from_version"] or "(unset)"
    archived = _archived_suffix(version_status(asset_name, record["proposed_version"]))
    approve = nova_command("nova label approve-move", asset, label, str(record["move_id"]))
    console.print(
        f"[green]✓[/green] proposed move {escape(record['move_id'])}: "
        f"{escape(label)} {escape(str(previous))} → "
        f"{escape(str(record['proposed_version']))}{escape(archived)} "
        f"(proposed_by={escape(str(record['proposed_by']))})\n"
        f"  Awaiting approval — run [bold]{escape(approve)}[/bold] as a different identity.",
        soft_wrap=True,
    )


@label_app.command("approve-move")
def label_approve_move_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>.")
    ],
    label: Annotated[str, typer.Argument(help="Protected label being moved.")],
    move_id: Annotated[
        str,
        typer.Argument(help="Pending move id, or pending protection-change id (ULID)."),
    ],
    reject: Annotated[
        bool,
        typer.Option("--reject", help="Reject the move instead (terminal)."),
    ] = False,
    note: Annotated[
        Optional[str],
        typer.Option("--note", help="Optional checker comment on the decision."),
    ] = None,
    identity: Annotated[
        str,
        typer.Option(
            "--identity",
            help=_SIGNER_IDENTITY_HELP.format(role="Approver", trust_role="approver"),
        ),
    ] = "",
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the updated move record as JSON.")
    ] = False,
) -> None:
    """Approve (or --reject) a pending protected-label move (checker step).

    The checker's key must already exist and be bound to --identity with
    the 'approver' role in the signer trust list (ADR-0312; exit 4
    otherwise). The maker's stored signature is re-verified (exit 3 if it no
    longer verifies). Self-approval is refused by bound identity and key
    fingerprint (SoD, ADR-0003/0058). A trusted checker can --reject a move
    whose maker no longer verifies, to free the label for a new proposal.
    When enough distinct approvals exist and the policy gate allows, the
    label is reassigned atomically with an ADR-0113 audit row that reuses
    this move's id (experimental, ADR-0114).

    The id may instead name a pending protection change (a relaxation proposed
    by 'nova label protect'). It applies, under the same signer and SoD rules,
    once as many distinct checkers approve as the protection in force when it
    was proposed requires; if that protection changed meanwhile, the change is
    superseded and never applies.

    Scope: one pending move or protection change.

    \b
    Examples:
      nova label approve-move prompt:triage production 01J2Q8ZK7M4YZ2K7N9DPBYK2WX
      nova label approve-move prompt:triage production 01J2Q8ZK7M4YZ2K7N9DPBYK2WX --reject
    """
    from novafabric.registry.labels import LabelError, version_status
    from novafabric.registry.protected_labels import approve_move, find_protection_change
    from novafabric.registry.signers import SignerVerificationError
    from novafabric.trust.keyring import KeyNotFoundError

    asset_type, asset_name = _parse_asset(asset)
    del asset_type  # moves are keyed by asset_name
    try:
        if find_protection_change(asset_name, move_id) is not None:
            _approve_protection_change(
                asset_name, label, move_id, identity, reject, note, json_output
            )
            return
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from None
    except (SignerVerificationError, KeyNotFoundError) as exc:
        raise _exit_for_signer_error(exc) from None
    try:
        record, detail = approve_move(
            asset_name,
            label,
            move_id,
            identity=identity or getpass.getuser(),
            reject=reject,
            note=note,
        )
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    except (SignerVerificationError, KeyNotFoundError) as exc:
        raise _exit_for_signer_error(exc) from None

    if json_output:
        typer.echo(json.dumps(record, indent=2, ensure_ascii=False))
        return
    previous = record["from_version"] or "(unset)"
    if record["state"] == "applied":
        archived = _archived_suffix(
            version_status(asset_name, record["proposed_version"])
        )
        console.print(
            f"[green]✓[/green] applied move {escape(move_id)}: "
            f"{escape(label)} {escape(str(previous))} → "
            f"{escape(str(record['proposed_version']))}{escape(archived)} "
            f"(approvals: {len(record['approvals'])})"
        )
    elif record["state"] == "rejected":
        console.print(
            f"[yellow]✗[/yellow] rejected move {escape(move_id)} — label not moved."
        )
    else:
        console.print(f"[yellow]…[/yellow] move {escape(move_id)}: {escape(str(detail))}")


def _approve_protection_change(
    asset_name: str,
    label: str,
    change_id: str,
    identity: str,
    reject: bool,
    note: Optional[str],
    json_output: bool,
) -> None:
    """Checker step for a protection change (errors propagate to the caller)."""
    from novafabric.registry.protected_labels import approve_protection_change

    record, detail = approve_protection_change(
        asset_name,
        label,
        change_id,
        identity=identity or getpass.getuser(),
        reject=reject,
        note=note,
    )
    if json_output:
        typer.echo(json.dumps(record, indent=2, ensure_ascii=False))
        return
    if record["state"] == "applied":
        console.print(
            f"[green]✓[/green] applied protection change {escape(change_id)} on "
            f"'{escape(label)}' "
            f"({_describe_change(record)}; approvals: "
            f"{len([a for a in record['approvals'] if a['decision'] == 'approve'])})"
        )
    elif record["state"] == "rejected":
        console.print(
            f"[yellow]✗[/yellow] rejected protection change {escape(change_id)} — "
            "protection unchanged."
        )
    else:
        console.print(
            f"[yellow]…[/yellow] protection change {escape(change_id)}: "
            f"{escape(str(detail))}"
        )


@label_app.command("status")
def label_status_cmd(
    asset: Annotated[
        str, typer.Argument(help="Asset as [<asset_type>:]<asset_name>.")
    ],
    label: Annotated[
        Optional[str],
        typer.Option("--label", "-l", help="Restrict to one label."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the full status record as JSON.")
    ] = False,
) -> None:
    """Label protection config, current targets, pending moves and protection changes.

    Scope: one asset (optionally one label) — experimental, ADR-0114.

    \b
    Examples:
      nova label status prompt:triage
      nova label status prompt:triage --label production --json
    """
    from novafabric.registry.labels import LabelError
    from novafabric.registry.protected_labels import label_status

    asset_type, asset_name = _parse_asset(asset)
    del asset_type  # status is keyed by asset_name
    try:
        status = label_status(asset_name, label)
    except (LabelError, ValueError) as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(json.dumps(status, indent=2, ensure_ascii=False))
        return

    protected = {p["label"]: p for p in status["protections"] if p["protected"]}
    if (
        not status["pointers"]
        and not protected
        and not status["pending_moves"]
        and not status["protection_changes"]
    ):
        console.print(
            f"No labels, protection, or pending moves for '{escape(asset_name)}'."
        )
        return

    table = Table(title=f"Label status of '{escape(asset_name)}'")
    table.add_column("Label", style="cyan")
    table.add_column("Target", justify="right")
    table.add_column("Protected")
    table.add_column("Required approvals", justify="right")
    seen = set()
    for r in status["pointers"]:
        config = protected.get(r["label"])
        table.add_row(
            escape(str(r["label"])) + (" (auto)" if r.get("auto") else ""),
            escape(str(r["target_version"])) + _archived_suffix(r.get("target_status")),
            "yes" if config else "no",
            str(config["required_approvals"]) if config else "-",
        )
        seen.add(r["label"])
    for name, config in protected.items():
        if name not in seen:
            table.add_row(
                escape(str(name)), "(unset)", "yes", str(config["required_approvals"])
            )
    console.print(table)

    if status["pending_moves"]:
        moves = Table(title="Moves (maker-checker)")
        moves.add_column("Move id")
        moves.add_column("Label", style="cyan")
        moves.add_column("Move", justify="right")
        moves.add_column("State")
        moves.add_column("Approvals", justify="right")
        moves.add_column("Proposed by")
        for m in status["pending_moves"]:
            previous = m["from_version"] or "(unset)"
            moves.add_row(
                escape(str(m["move_id"])),
                escape(str(m["label"])),
                f"{escape(str(previous))} → {escape(str(m['proposed_version']))}",
                escape(str(m["state"])),
                f"{len([a for a in m['approvals'] if a['decision'] == 'approve'])}"
                f"/{m.get('required_approvals', 1)}",
                escape(str(m["proposed_by"])),
            )
        console.print(moves)

    if status["protection_changes"]:
        changes = Table(title="Protection changes (maker-checker)")
        changes.add_column("Change id")
        changes.add_column("Label", style="cyan")
        changes.add_column("Change")
        changes.add_column("State")
        changes.add_column("Approvals", justify="right")
        changes.add_column("Proposed by")
        for c in status["protection_changes"]:
            approvals = len([a for a in c["approvals"] if a["decision"] == "approve"])
            changes.add_row(
                escape(str(c["change_id"])),
                escape(str(c["label"])),
                _describe_change(c),
                escape(str(c["state"])),
                f"{approvals}/{c['base_required_approvals']}",
                escape(str(c["proposed_by"])),
            )
        console.print(changes)
