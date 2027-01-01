from __future__ import annotations

import getpass
import json
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console

from novafabric._command_line import nova_command
from novafabric._oneline import question_text
from novafabric._paths import promote_signers_path
from novafabric._safe_path import publish_text
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_writable_file
from novafabric.registry.service import (
    AssetNotFoundError,
    InvalidLifecycleTransitionError,
    PromotionBlockedError,
    SelfApprovalError,
    SoDViolationError,
    approve_promotion,
    asset_spec_sha256,
    get_open_proposal,
    new_proposal_id,
    promote_asset_direct,
    propose_promotion,
)
from novafabric.registry.signers import (
    SignerVerificationError,
    approval_payload,
    proposal_payload,
)
from novafabric.spec.models import AssetStatus, AssetType
from novafabric.trust.keyring import (
    KeyNameCollisionError,
    KeyNotFoundError,
    ensure_keypair,
    key_path_for,
    public_key_b64,
    sign_payload,
)

console = Console(emoji=False)

promote_app = typer.Typer(
    help="Promote assets (direct single-actor or maker-checker SoD).",
    no_args_is_help=True,
)

#: Exit codes for maker-checker failures, consistent with `nova seal verify` (ADR-0059):
#: 3 = proposal-side signature/trust failure, 4 = approval-side, 6 = self-approval.
EXIT_PROPOSAL_SIGNATURE = 3
EXIT_APPROVAL_SIGNATURE = 4
EXIT_SELF_APPROVAL = 6

_IDENTITY_HELP = (
    "Signer identity. REQUIRED: it must name a keyring key created with "
    "`nova promote keygen` and bound to this identity in the signer trust list "
    "(ADR-0312). There is no default."
)


def _load_signing_key(identity: str) -> tuple[Any, str]:
    """Load an existing keyring key; never create one on the propose/approve path."""
    try:
        return ensure_keypair(identity, create=False)
    except KeyNotFoundError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from None


def _parse_ref(asset_ref: str) -> tuple[str, str]:
    if "@" not in asset_ref:
        console.print("[red]Must specify version: name@version[/red]")
        raise typer.Exit(code=1)
    name, version = asset_ref.rsplit("@", 1)
    return name, version


def _require_score_records(scores_file: Path, metric: str) -> None:
    """Exit 1 unless *scores_file* holds at least one boolean record for *metric*."""
    from novafabric.eval.score_store import names_capsule_log, scores_at  # noqa: PLC0415
    from novafabric.eval.scores import (  # noqa: PLC0415
        boolean_metric_outcomes,
        caveats_of,
        effective_scores,
    )

    # The gate reads the file again, so a pipe would be empty the second time.
    if not scores_file.is_file() and not names_capsule_log(scores_file):
        console.print(
            f"[red]--scores-file must be a regular file: {escape(str(scores_file))}[/red]",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)
    try:
        scores = scores_at(scores_file)
        outcomes = boolean_metric_outcomes(scores, metric)
    except ValueError as exc:
        console.print(str(exc), style="red", markup=False, soft_wrap=True)
        raise typer.Exit(code=1) from None
    if not outcomes:
        console.print(
            f"No score records for metric {metric!r} in {scores_file}: "
            "the significance gate has nothing to evaluate.",
            style="red",
            markup=False,
            soft_wrap=True,
        )
        raise typer.Exit(code=1)
    for note in caveats_of(s for s in effective_scores(scores) if s.name == metric):
        typer.echo(f"Note: {note}", err=True)


class _KeyringSigner:
    """Adapt a keyring Ed25519 key to the DSSE signer protocol (`sign` + `keyid`)."""

    def __init__(self, private_key: Any, key_fp: str) -> None:
        self._key = private_key
        self.keyid = key_fp

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)  # type: ignore[no-any-return]


def _emit_slsa_provenance(
    *,
    result: dict[str, Any],
    name: str,
    version: str,
    identity: str,
    gated: bool,
    out_path: Path,
    ml_profile: bool = False,
    chosen: bool = True,
) -> Path:
    """Emit a DSSE-signed SLSA v1 provenance for a successful promotion (NF-031/NF-057)."""
    from novafabric.envelopes.slsa import (  # noqa: PLC0415
        ml_promotion_provenance,
        promotion_provenance,
    )
    from novafabric.evidence.intoto import dsse_sign  # noqa: PLC0415
    from novafabric.registry.service import stored_spec_sha256  # noqa: PLC0415

    # Content-address the asset by the sha256 of its registered spec (authoritative content),
    # read from the registry: an archived asset's record can hold replaced characters.
    asset_sha256 = stored_spec_sha256(str(result["id"]))
    gate = "significance-gate/v1" if gated else None
    if ml_profile:
        # SLSA-for-ML (NF-057): bind the promoted model to the digest of the asset's
        # recorded eval results — the evidence the gate read, not values this command
        # chose (review cli-b-13). No recorded eval → no eval-verdict byproduct.
        from novafabric.registry.service import (  # noqa: PLC0415
            eval_verdict_sha256 as _verdict_digest,
        )

        eval_verdict_sha256 = _verdict_digest(str(result.get("id", "")))
        if eval_verdict_sha256 is None:
            console.print(
                "[yellow]⚠[/yellow] no eval result is recorded for "
                f"{escape(f'{name}@{version}')}: the SLSA-for-ML provenance carries "
                "no eval-verdict byproduct.",
                soft_wrap=True,
            )
        statement = ml_promotion_provenance(
            asset_ref=f"{name}@{version}",
            asset_sha256=asset_sha256,
            eval_verdict_sha256=eval_verdict_sha256,
            decision="promoted",
            gate=gate,
            invocation_id=result.get("id"),
        )
    else:
        statement = promotion_provenance(
            asset_ref=f"{name}@{version}",
            asset_sha256=asset_sha256,
            decision="promoted",
            gate=gate,
            invocation_id=result.get("id"),
        )
    private_key, key_fp = ensure_keypair(identity)
    envelope = dsse_sign(statement, _KeyringSigner(private_key, key_fp))
    return publish_text(out_path, json.dumps(envelope, indent=2), chosen=chosen)


def _checked_slsa_path(out: Optional[Path], name: str, version: str) -> Path:
    """Where the provenance goes, refused now if it cannot be written there.

    Checked before the promotion: afterwards the asset has moved, and running the
    command again is refused, so the provenance could no longer be made.
    """
    out_path = out or Path(f"{name}-{version}.slsa.json")
    require_writable_file(out_path, "--slsa-out")
    if out is None:  # a named path is checked for every command
        from novafabric.cli._sealed_output import check_chosen_output  # noqa: PLC0415

        check_chosen_output(out_path, flag="--slsa-out")
    return out_path


@promote_app.command("direct")
def promote_direct_cmd(
    asset_ref: str = typer.Argument(..., help="name@version"),
    to: AssetStatus = typer.Option(..., "--to", help="Target status"),
    force: bool = typer.Option(
        False, "--force", help="Bypass eval gate (requires confirmation)"
    ),
    significance_gate: bool = typer.Option(
        False,
        "--significance-gate",
        help=(
            "Opt-in: block promotion on a STATISTICALLY SIGNIFICANT eval regression "
            "(Wald SPRT over the recent pass/fail sequence, ADR-0080) instead of a "
            "single passing eval. Noise / inconclusive evidence does not block."
        ),
    ),
    scores_file: Optional[Path] = typer.Option(
        None,
        "--scores-file",
        exists=True,
        dir_okay=False,
        help=(
            "With --significance-gate: source the pass/fail sequence from this "
            "evidence-grade scores.jsonl instead of the eval_results table (NF-007). "
            "The file must hold at least one record for --metric."
        ),
    ),
    metric: str = typer.Option(
        "task_pass", "--metric", help="Boolean metric name to read from --scores-file."
    ),
    slsa_provenance: bool = typer.Option(
        False,
        "--slsa-provenance",
        help=(
            "On successful promotion, also emit a DSSE-signed SLSA v1 provenance "
            "(slsa.dev/provenance/v1, NF-031/ADR-0096) recording the promotion decision "
            "and gate. Written to <name>-<version>.slsa.json (or --slsa-out). Opt-in; "
            "promotion behavior is otherwise unchanged."
        ),
    ),
    slsa_ml_profile: bool = typer.Option(
        False,
        "--slsa-ml-profile",
        help=(
            "With --slsa-provenance, emit the SLSA-for-ML profile (NF-057, ADR-0105): "
            "buildType promote-ml/v1 plus an eval-verdict byproduct: the sha256 of the "
            "asset's recorded eval results (omitted when none is recorded). Use for "
            "model assets."
        ),
    ),
    slsa_out: Optional[Path] = typer.Option(
        None, "--slsa-out", help="Output path for the --slsa-provenance envelope."
    ),
    identity: str = typer.Option(
        default_factory=getpass.getuser,
        help="Signing identity (keyring key) for --slsa-provenance.",
    ),
) -> None:
    """Promote an asset directly (single-actor, no maker-checker).

    Moves the asset through the lifecycle: draft → development → staging → production.
    A protected stage (production) is refused unless the `promote_direct` policy action
    explicitly allows it (ADR-0312); --force does not bypass that. Use
    `nova promote propose` + `nova promote approve` for maker-checker SoD.

    Scope: single asset.

    \b
    Examples:
      nova promote direct my-agent@v1.1 --to staging
      nova promote direct my-agent@v1.1 --to staging --significance-gate
    """
    name, version = _parse_ref(asset_ref)

    if force:
        confirmed = typer.prompt(
            f"Type the asset name '{question_text(name)}' to confirm forced promotion"
        )
        if confirmed != name:
            console.print("[red]Confirmation failed. Aborting.[/red]")
            raise typer.Exit(code=1)

    if significance_gate and scores_file is not None and not force:
        _require_score_records(scores_file, metric)
    slsa_path = _checked_slsa_path(slsa_out, name, version) if slsa_provenance else None

    try:
        result = promote_asset_direct(
            name,
            version,
            to,
            actor="cli-user",
            force=force,
            significance_gate=significance_gate,
            sig_scores_path=scores_file,
            sig_scores_metric=metric,
        )
    except (AssetNotFoundError, InvalidLifecycleTransitionError, PromotionBlockedError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1)

    tag = " [yellow](forced)[/yellow]" if result["forced_promotion"] else ""
    console.print(
        f"[green]Promoted[/green] {escape(f'{name}@{version}')} → {escape(result['status'])}{tag}"
    )

    # The registry runs the significance gate only for an unforced agent promotion
    # into staging or production.
    gate_ran = (
        significance_gate
        and not force
        and result["asset_type"] == AssetType.agent.value
        and to in (AssetStatus.staging, AssetStatus.production)
    )
    if significance_gate and not gate_ran:
        console.print(
            "[yellow]⚠[/yellow] the significance gate did not run: it applies to agent "
            "assets promoted to staging or production, and --force skips it.",
            soft_wrap=True,
        )

    if slsa_path is not None:
        prov_path = _emit_slsa_provenance(
            result=result,
            name=name,
            version=version,
            identity=identity,
            gated=gate_ran,
            out_path=slsa_path,
            chosen=slsa_out is not None,
            ml_profile=slsa_ml_profile,
        )
        profile = "SLSA-for-ML " if slsa_ml_profile else ""
        console.print(
            f"[green]✓[/green] {escape(profile)}SLSA provenance written: {escape(str(prov_path))}",
            soft_wrap=True,
        )


@promote_app.command("keygen")
def promote_keygen_cmd(
    identity: str = typer.Option(
        ..., "--identity", help="Identity to create an Ed25519 keyring key for."
    ),
) -> None:
    """Create a maker-checker signing key and print its signer trust-list entry.

    The only command that creates a keyring key for `propose` / `approve` (ADR-0312)
    and for the checker of `nova annotate confirm`.
    Idempotent: an existing key is never overwritten. The key is not trusted until an
    operator adds the printed entry to the signer trust list (keep only the roles the
    person actually holds).

    Scope: local keyring.

    \b
    Examples:
      nova promote keygen --identity alice
    """
    path = key_path_for(identity)
    existed = path.exists()
    try:
        private_key, key_fp = ensure_keypair(identity, create=True)
    except KeyNameCollisionError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from None
    state = "already exists (unchanged)" if existed else "created"
    console.print(
        escape(f"Key for {identity!r} {state}: {path} (fingerprint {key_fp})"), soft_wrap=True
    )
    console.print(
        "To bind it, an operator adds this entry under `signers:` in "
        f"{escape(str(promote_signers_path()))}:",
        soft_wrap=True,
    )
    # Plain stdout: the stanza must be copy-pasteable YAML, free of Rich markup/wrapping.
    typer.echo(
        f"  - identity: {json.dumps(identity)}\n"
        f"    public_key: {public_key_b64(private_key.public_key())}\n"
        f"    fingerprint: {key_fp}\n"
        "    roles: [proposer, approver]"
    )


@promote_app.command("propose")
def promote_propose_cmd(
    asset_ref: str = typer.Argument(..., help="name@version"),
    to: AssetStatus = typer.Option(..., "--to", help="Target status"),
    identity: str = typer.Option(..., "--identity", help=_IDENTITY_HELP),
) -> None:
    """Propose a promotion for maker-checker review (maker step).

    Signs the proposal (proposal id, asset, target stage) with the keyring key for
    --identity. The signature is verified against the signer trust list before the
    proposal is stored; it must then be approved by a different bound identity with
    `nova promote approve`. Exit 3: the signature or its trust-list binding failed.

    Scope: single asset.

    \b
    Examples:
      nova promote propose my-agent@v1.1 --to production --identity alice
    """
    name, version = _parse_ref(asset_ref)

    private_key, key_fp = _load_signing_key(identity)
    proposal_id = new_proposal_id()
    try:
        spec_sha256 = asset_spec_sha256(name, version)
    except AssetNotFoundError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from None
    payload = proposal_payload(
        proposal_id=proposal_id, name=name, version=version, to_status=to.value,
        spec_sha256=spec_sha256,
    )
    sig = sign_payload(private_key, payload)

    try:
        result = propose_promotion(
            name=name,
            version=version,
            to_status=to,
            proposer=identity,
            proposer_key_fp=key_fp,
            proposer_sig=sig,
            proposal_id=proposal_id,
        )
    except SignerVerificationError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=EXIT_PROPOSAL_SIGNATURE) from None
    except (AssetNotFoundError, InvalidLifecycleTransitionError, SoDViolationError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1)

    superseded = (
        f"\n  superseded {result['superseded_reason']} proposal: "
        f"{escape(str(result['superseded']))}"
        if result.get("superseded")
        else ""
    )
    approve = nova_command("nova promote approve", asset_ref, options=[("--identity", "APPROVER")])
    console.print(
        f"[green]Proposal created[/green] {escape(result['proposal_id'])}\n"
        f"  {escape(f'{name}@{version}')} → {escape(result['to_status'])}\n"
        f"  proposer: {escape(str(result['proposer']))} "
        f"(key fp: {escape(key_fp)}, signature verified)"
        f"{superseded}\n"
        f"  Run [bold]{escape(approve)}[/bold] "
        "as a different bound identity to complete."
    )


@promote_app.command("approve")
def promote_approve_cmd(
    asset_ref: str = typer.Argument(..., help="name@version"),
    identity: str = typer.Option(..., "--identity", help=_IDENTITY_HELP),
) -> None:
    """Approve a pending promotion proposal (checker step).

    Countersigns the open proposal (bound to its id, target stage and the maker's
    signature) with the keyring key for --identity. Both signatures are verified
    against the signer trust list and the two keys must be bound to different
    identities. Exit 3: the proposal is unverified or its signature fails. Exit 4:
    the approval signature or its binding fails. Exit 6: self-approval.

    Scope: single asset.

    \b
    Examples:
      nova promote approve my-agent@v1.1 --identity bob
    """
    name, version = _parse_ref(asset_ref)

    private_key, key_fp = _load_signing_key(identity)
    proposal = get_open_proposal(name, version)
    if proposal is None:
        ref = escape(f"{name}@{version}")
        console.print(f"[red]No open promotion proposal found for '{ref}'.[/red]")
        raise typer.Exit(code=1)
    try:
        # The checker signs the content as it is now (rlr-04).
        spec_sha256 = asset_spec_sha256(name, version)
    except AssetNotFoundError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1) from None
    payload = approval_payload(
        proposal_id=str(proposal["proposal_id"]),
        name=name,
        version=version,
        to_status=str(proposal["to_status"]),
        proposer_sig=str(proposal["proposer_sig"]),
        spec_sha256=spec_sha256,
    )
    sig = sign_payload(private_key, payload)

    try:
        result = approve_promotion(
            name=name,
            version=version,
            approver=identity,
            approver_key_fp=key_fp,
            approver_sig=sig,
        )
    except SignerVerificationError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        code = EXIT_PROPOSAL_SIGNATURE if exc.party == "proposer" else EXIT_APPROVAL_SIGNATURE
        raise typer.Exit(code=code) from None
    except SelfApprovalError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=EXIT_SELF_APPROVAL) from None
    except (
        AssetNotFoundError,
        InvalidLifecycleTransitionError,  # the status moved on since the proposal
        SoDViolationError,
        PromotionBlockedError,
    ) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=1)

    console.print(
        f"[green]Promotion approved and executed[/green] "
        f"{escape(f'{name}@{version}')} → {escape(result['status'])}\n"
        f"  proposal: {escape(result['proposal_id'])}\n"
        f"  approver: {escape(str(result['approver']))} "
        f"(key fp: {escape(key_fp)}, signatures verified)"
    )
