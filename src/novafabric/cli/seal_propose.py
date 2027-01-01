"""CLI commands: nova seal sign / propose / approve / verify / bypass / log verify.

NovaSeal maker-checker signing workflow using linked DSSE envelopes,
and direct capsule signing via ``nova seal sign`` (local or Sigstore backend).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import typer
from rich.console import Console
from rich.text import Text

from novafabric import _paths as _nf_paths
from novafabric._bounded_read import read_regular_bytes
from novafabric._capsule_fs import CapsuleManifestTooLargeError, read_manifest_bytes
from novafabric._command_line import gap, nova_command
from novafabric._oneline import visible_text
from novafabric._safe_path import is_safe_path_segment, named_directory
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import (
    policy_db_to_read,
    require_local_path,
    require_sqlite_database,
)
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.exceptions import (
    BundleNotFoundError,
    DamagedBundleError,
    PolicyNotFoundError,
)
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    EnvelopeError,
    PromoteTrust,
    build_approval_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
    validate_predicate,
    verify_promote_envelope,
)
from novafabric.promote.verifier import (
    ReplacedDecision,
    replaced_decisions,
    signed_object,
    verify_sod,
)

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


def _shown(value: object) -> str:
    """*value* literally and without a line break: each is spelled as its escape.

    For text that someone else signed. ``safe`` alone keeps newlines, so a field could
    add a line that reads like one of this command.
    """
    return escape(visible_text(value))


def _print_under(head: Text, value: object, *, to: Console) -> None:
    """Print *head* and then *value*, which wraps under itself and never under *head*.

    Wrapped at the edge of the terminal, padding in a signed text could put words of its
    choice at the start of a line.
    """
    for row in _rows(visible_text(value), max(to.width - head.cell_len, 20)):
        to.print(head + Text(row), soft_wrap=True)
        head = Text(" " * head.cell_len)


def _rows(text: str, width: int) -> list[str]:
    """*text* in pieces that no terminal of *width* columns wraps again, cut after a space.

    How wide a terminal draws a character outside ASCII depends on the terminal, so each
    counts as two columns, the most that one gets. Such text may wrap early, never late.
    """
    rows, start = [], 0
    while start < len(text):
        used, end = 0, start
        while end < len(text) and used + (columns := 1 if text[end].isascii() else 2) <= width:
            used, end = used + columns, end + 1
        if end < len(text):
            end = text.rfind(" ", start, end) + 1 or end
        rows.append(text[start:end])
        start = end
    return rows or [""]


class _LogUnder(logging.Handler):
    """Prints a warning of the log as the seal commands print signed text.

    It can repeat stored text too. Without a handler Python writes it to stderr as it is.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            _print_under(Text("Warning: ", style="yellow"), self.format(record), to=err_console)
        except Exception:  # noqa: BLE001 -- what logging does: a log line stops no command
            self.handleError(record)


@contextmanager
def _log_under() -> Iterator[None]:
    """Print the warnings of NovaFabric's log through :class:`_LogUnder` meanwhile."""
    handler, logger = _LogUnder(logging.WARNING), logging.getLogger("novafabric")
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)


def _print_field(label: str, value: object) -> None:
    """Print one signed field of a proposal."""
    _print_under(Text(f"  {label + ':':<15}"), value, to=console)


seal_app = typer.Typer(
    help="NovaSeal cryptographic signing (init, propose, approve, verify).",
    no_args_is_help=True,
)

_DB_HELP = (
    "Promotion-policy SQLite DB. Default: the NovaSeal Merkle log — "
    "NOVAFABRIC_SEAL_DB_PATH, then merkle_db in novaseal.yaml, then "
    "$NOVAFABRIC_HOME/novaseal-merkle.db (the store the dashboard reads)."
)
_DB_UNUSED_HELP = (
    "Accepted for compatibility; this command does not read the policy "
    "(nova seal propose and nova seal verify do)."
)
_DB_BYPASS_HELP = (
    "Promotion-policy SQLite DB, read to refuse a window longer than the latest "
    "policy allows. Default: as for nova seal verify."
)
_DATA_DIR_HELP = (
    "Promote-bundle data directory; bundles live under <data-dir>/promote/<capsule-id>/. "
    "Default: $NOVAFABRIC_HOME, else $XDG_DATA_HOME/novafabric, else "
    "~/.local/share/novafabric. With NOVAFABRIC_HOME unset the default also reads, "
    "and leaves unchanged, the older locations; see nova seal migrate-bundles."
)

_CA_BUNDLE_HELP = (
    "PEM CA bundle that proposer, approver, policy and bypass signers must chain to "
    "(ADR-0315). Defaults to $NOVAFABRIC_PROMOTE_CA_BUNDLE; with neither, verification "
    "refuses every signer."
)
_INSECURE_HELP = (
    "Accept any self-signed signer certificate (no identity check). Local development "
    "only; same as NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED=1."
)


def _bundle_store(data_dir: Path | None) -> PromoteBundleStore:
    """The store in *data_dir*; without one, the default store, which also reads older places."""
    if data_dir is not None:
        return PromoteBundleStore(data_dir)
    base = _nf_paths.seal_data_dir()
    return PromoteBundleStore(base, fallback_dirs=_nf_paths.seal_fallback_data_dirs(base))


def _policy_db(db: Path | None) -> Path:
    """An explicit ``--db``, else the resolved NovaSeal log (exit 2 if it cannot be used)."""
    if db is not None:
        return db
    from novafabric.promote.policy_location import (  # noqa: PLC0415
        PolicyDbLocationError,
        default_policy_db,
    )

    try:
        return default_policy_db()
    except PolicyDbLocationError as exc:
        err_console.print(f"[red]Error:[/red] {escape(exc)}")
        raise typer.Exit(code=2) from None


def _print_legacy_policy_hint(explicit_db: bool) -> None:
    """Name the pre-2026-10-23 default store when a policy may still be there."""
    if explicit_db:
        return
    from novafabric.promote.policy_location import legacy_policy_db  # noqa: PLC0415

    legacy = legacy_policy_db()
    if legacy is not None:
        err_console.print(
            f"[yellow]Note:[/yellow] a policy store exists at the old default {escape(legacy)}. "
            f"Pass [bold]--db {escape(legacy)}[/bold], or re-sign the policy without --db."
        )


def _promote_trust(ca_bundle: Path | None, insecure_self_signed: bool) -> PromoteTrust:
    try:
        return PromoteTrust.resolve(ca_bundle, insecure_self_signed=insecure_self_signed)
    except EnvelopeError as exc:
        err_console.print(f"[red]Error:[/red] {escape(exc)}")
        raise typer.Exit(code=2) from exc


def _refuse_broken_seal(manifest_path: Path) -> None:
    """Exit 2, signing nothing, when *manifest_path* sits in a capsule whose seal fails."""
    capsule_dir = manifest_path.parent
    # os.path: inline JSON is no file name, and Path.is_file raises on a long one.
    if not os.path.isfile(manifest_path) or not os.path.lexists(capsule_dir / ".seal"):
        return
    from novafabric.compliance.export._seal_guard import (
        CapsuleSealInvalidError,
        seal_is_valid_or_refuse,
    )

    try:
        seal_is_valid_or_refuse(capsule_dir)
    except CapsuleSealInvalidError as exc:
        err_console.print(
            f"Refused: the seal of {named_directory(capsule_dir).name} failed verification "
            f"(reason: {exc.reason}); nothing was signed. "
            f"Run `{nova_command('nova verify', capsule_dir)}` to list the problem.",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
        raise typer.Exit(code=2) from None


def _say_trust_flags(manifest_path: Path) -> None:
    """Print the flags of the capsule the signed manifest sits in, if it sits in one."""
    capsule_dir = manifest_path.parent
    if not os.path.isfile(manifest_path) or not (
        (capsule_dir / "capsule.yaml").exists() or os.path.lexists(capsule_dir / ".seal")
    ):
        console.print("  Capsule seal: not checked (the manifest is not in a capsule)")
        return
    from novafabric.trust.trust_flags import capsule_trust_flags

    flags = capsule_trust_flags(capsule_dir)
    console.print(f"  {flags.seal_line()}", markup=False, soft_wrap=True)
    for problem in flags.problems():
        console.print(f"  ! {problem}", markup=False, soft_wrap=True)


@seal_app.command("sign")
def seal_sign_cmd(
    capsule_manifest: str = typer.Argument(
        ...,
        help="Path to a capsule manifest JSON file, or inline JSON string to sign",
    ),
    backend: str = typer.Option(
        "local",
        "--backend",
        help="Signing backend: 'local' (ECDSA P-256, default) or 'sigstore' (keyless).",
        show_default=True,
    ),
    capsule_id: str = typer.Option(
        "",
        "--capsule-id",
        help="Capsule ID for Sigstore bundle storage (defaults to SHA-256 of manifest).",
    ),
    home: str = typer.Option(
        "",
        "--home",
        help="NovaFabric home dir for bundle storage (default: ~/.novafabric).",
    ),
) -> None:
    """Sign a capsule manifest directly (maker step, no checker required).

    ``--backend local`` (the default) is **not implemented** here and exits 2
    having signed nothing: a capsule is sealed with the local key by
    ``nova capture`` (when ``novaseal.yaml`` exists), or through the maker-checker
    workflow with ``nova seal propose``. It exited 0 before, so
    ``nova seal sign m.json && publish`` published an unsigned manifest.

    With ``--backend sigstore``, performs Sigstore keyless signing via OIDC.
    Requires: pip install 'novafabric\\[sigstore]'.  The resulting Sigstore
    bundle is stored under ``<home>/sigstore/<capsule_id>.bundle.json``. A manifest
    that sits in a capsule whose seal fails verification is refused (exit 2) before
    any signing or network step.

    After signing, it says whether the capsule's own seal verifies and prints
    capture_incomplete or capture_tampered. Those flags do not stop the signing.

    Scope: single capsule.

    \b
    Examples:
      # Sign with Sigstore keyless backend
      nova seal sign path/to/manifest.json --backend sigstore

      # Sign with Sigstore and explicit capsule ID
      nova seal sign path/to/manifest.json --backend sigstore \\
        --capsule-id abc123 --home ~/.novafabric
    """
    require_local_path(home, "--home")
    import json as _json
    from pathlib import Path as _Path

    # -- Load manifest bytes ------------------------------------------------
    manifest_path = _Path(capsule_manifest)
    if os.path.exists(capsule_manifest):  # False, not an error, for a long inline JSON
        try:
            # A seal of a larger manifest could not be checked.
            manifest_bytes = read_manifest_bytes(manifest_path)
        except CapsuleManifestTooLargeError as exc:
            err_console.print(
                f"{exc}; nothing was signed.", markup=False, highlight=False, soft_wrap=True
            )
            raise typer.Exit(code=1) from None
        except OSError as exc:
            hint = " Pass its capsule.yaml." if manifest_path.is_dir() else ""
            err_console.print(
                f"Cannot read {capsule_manifest!r} ({exc.strerror}); nothing was signed.{hint}",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
            raise typer.Exit(code=1) from None
    else:
        # Treat as inline JSON
        try:
            _json.loads(capsule_manifest)  # validate JSON
            manifest_bytes = capsule_manifest.encode("utf-8")
        except (_json.JSONDecodeError, ValueError):
            err_console.print(
                f"[red]Error:[/red] {escape(repr(capsule_manifest))} is neither a valid path "
                "nor valid JSON."
            )
            raise typer.Exit(code=1)

    # It names the stored bundle, and a public log entry cannot be taken back.
    if capsule_id and not is_safe_path_segment(capsule_id):
        err_console.print(
            "[red]Error:[/red] --capsule-id is a name, not a path; nothing was signed."
        )
        raise typer.Exit(code=1)

    effective_capsule_id = capsule_id or hashlib.sha256(manifest_bytes).hexdigest()
    home_path = _Path(home) if home else _nf_paths.nova_home()

    # -- Backend dispatch ---------------------------------------------------
    if backend == "local":
        # Review cli-b-04: exiting 0 here let a caller publish an unsigned manifest.
        err_console.print(
            "[red]Error:[/red] nova seal sign --backend local is not implemented — "
            "nothing was signed. Seal with [bold]nova capture[/bold] (NovaSeal config), "
            "or use [bold]nova seal propose[/bold] for the maker-checker workflow, or "
            "--backend sigstore."
        )
        raise typer.Exit(code=2)

    elif backend == "sigstore":
        # A Sigstore entry is public and cannot be taken back: refuse, before any
        # token or network step, a manifest of a capsule whose own seal fails.
        _refuse_broken_seal(manifest_path)
        try:
            from novafabric.trust.novaseal.sigstore_signer import (
                AirGappedError,
                SigstoreBundleStore,
                SigstoreSigner,
                air_gapped,
            )
        except ImportError:  # pragma: no cover — should never happen (same package)
            err_console.print(
                "[red]Error:[/red] Could not import sigstore_signer module."
            )
            raise typer.Exit(code=1)

        # Check sigstore is installed before signing
        try:
            import sigstore  # noqa: F401  # type: ignore[import-not-found,unused-ignore]
        except ImportError:
            err_console.print(
                "[red]Error:[/red] Sigstore backend requires: "
                r"pip install novafabric\[sigstore]"
            )
            raise typer.Exit(code=1)

        signer = SigstoreSigner()
        if not air_gapped():
            console.print(
                "[bold]Sigstore keyless signing[/bold] — obtaining OIDC token..."
            )
        try:
            bundle_dict = signer.sign_artifact(manifest_bytes)
        except AirGappedError as exc:
            err_console.print(str(exc), style="red", markup=False, soft_wrap=True)
            raise typer.Exit(code=1)
        except RuntimeError as exc:
            err_console.print(f"[red]Sigstore signing failed:[/red] {escape(exc)}")
            raise typer.Exit(code=1)

        bundle_path = SigstoreBundleStore.store_bundle(
            capsule_id=effective_capsule_id,
            bundle_dict=bundle_dict,
            home=home_path,
        )

        from novafabric.trust.novaseal.sigstore_signer import (
            _extract_identity,
            _extract_rekor_log_index,
        )

        identity = _extract_identity(bundle_dict)
        rekor_log_index = _extract_rekor_log_index(bundle_dict)

        console.print(f"[green]Sigstore bundle stored:[/green] {escape(bundle_path)}")
        _say_trust_flags(manifest_path)
        console.print(f"  capsule_id:      {escape(effective_capsule_id)}")
        if identity:
            console.print(f"  identity:        {escape(identity)}")
        if rekor_log_index is not None:
            console.print(f"  rekor_log_index: {escape(rekor_log_index)}")
        from novafabric.trust.novaseal.sigstore_signer import SIGSTORE_PAYLOAD_FILES

        # `nova verify` takes a capsule directory, and reads these files of it.
        in_capsule = manifest_path.name in SIGSTORE_PAYLOAD_FILES and os.path.isfile(manifest_path)
        verify = nova_command(
            "nova verify",
            manifest_path.parent if in_capsule else gap("capsule_dir"),
            options=[
                ("--backend", "sigstore"),
                ("--capsule-id", effective_capsule_id),
                ("--home", home) if home else None,
            ],
        )
        console.print(f"  Run [bold]{escape(verify)}[/bold] to verify.", soft_wrap=True)

    else:
        err_console.print(
            f"[red]Error:[/red] Unknown backend {escape(repr(backend))}. "
            "Choose 'local' or 'sigstore'."
        )
        raise typer.Exit(code=1)


@seal_app.command("propose")
def seal_propose_cmd(
    capsule_id: str = typer.Argument(
        ..., help="Run id of the capsule to propose, or the capsule directory path"
    ),
    justification: str = typer.Option(..., "--justification", "-j", help="Promotion justification"),
    key: Path = typer.Option(..., "--key", help="Path to ECDSA P-256 private key PEM"),
    cert: Path = typer.Option(..., "--cert", help="Path to X.509 certificate PEM"),
    target_env: str = typer.Option("staging", "--target-env", help="Target environment"),
    db_path: Path | None = typer.Option(
        None, "--db", parser=policy_db_to_read, metavar="PATH", help=_DB_HELP
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help=_DATA_DIR_HELP),
) -> None:
    """Propose a NovaSeal signature for a capsule (maker step).

    Creates a signed proposal envelope stored in the bundle store that must be
    countersigned by a separate key-holder using `nova seal approve`.

    Scope: single capsule.

    \b
    Examples:
      nova seal propose <capsule-id> --justification "Ready for production" \\
        --key ~/.novafabric/keys/alice.key --cert ~/.novafabric/keys/alice.crt

      nova seal propose <capsule-id> --justification "Staging sign-off" \\
        --target-env staging \\
        --key ~/.novafabric/keys/alice.key --cert ~/.novafabric/keys/alice.crt
    """
    require_local_path(data_dir, "--data-dir")
    require_local_path(db_path, "--db")
    # Validate justification length before any signing
    if len(justification) < 20:
        err_console.print(
            "[red]Error:[/red] justification must be at least 20 characters "
            f"(got {len(justification)})"
        )
        raise typer.Exit(code=1)

    from novafabric.trust.novaseal.log_location import shown_location  # noqa: PLC0415

    # Load policy
    explicit_db = db_path is not None
    db_path = _policy_db(db_path)
    try:
        policy_store = PolicyStore(db_path)
        policy_store.get_latest()  # ensure a policy exists
        policy_version = str(policy_store.get_latest_version())
    except PolicyNotFoundError:
        err_console.print(
            f"[red]Error:[/red] No promotion policy found in {escape(shown_location(db_path))}. "
            "Run [bold]nova policy sign[/bold] first."
        )
        _print_legacy_policy_hint(explicit_db)
        raise typer.Exit(code=1)

    # Extract proposer subject from cert
    from cryptography.x509 import NameOID, load_pem_x509_certificate
    try:
        cert_obj = load_pem_x509_certificate(read_regular_bytes(cert))
        attrs = cert_obj.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        proposer_subject = str(attrs[0].value) if attrs else cert_obj.subject.rfc4514_string()
    except Exception as exc:  # pragma: no cover
        err_console.print(f"[red]Error:[/red] Failed to read certificate: {escape(exc)}")
        raise typer.Exit(code=1)

    # Review cli-b-01: sign the capsule's real content digest, never a hash of its id.
    capsule_digest_hex = _capsule_digest_or_exit(capsule_id, "nothing was proposed")
    _refuse_stale_evidence_or_exit(capsule_id, capsule_digest_hex)
    capsule_ref = capsule_id  # as typed: the run id alone is found in the default store only
    # Bundles are keyed by the run id: a path reference is stored under its capsule's id.
    capsule_id = _run_id_or_exit(capsule_id)

    # Build predicate
    predicate = build_proposal_predicate(
        capsule_id=capsule_id,
        capsule_digest_hex=capsule_digest_hex,
        target_env=target_env,
        justification=justification,
        proposer_subject=proposer_subject,
        policy_version=policy_version,
    )

    # Validate against schema
    from novafabric.promote.exceptions import PredicateValidationError
    try:
        validate_predicate("promote_proposal_v1.json", predicate)
    except PredicateValidationError as exc:  # pragma: no cover
        err_console.print(f"[red]Schema validation error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)

    # Sign
    payload = json.dumps(predicate).encode()
    try:
        envelope = sign_promote_envelope(payload, PROPOSAL_PAYLOAD_TYPE, key, cert)
    except Exception as exc:
        err_console.print(f"[red]Signing error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)

    # Store
    bundle_store = _bundle_store(data_dir)
    proposal_uuid = bundle_store.put_proposal(capsule_id, envelope)

    console.print(f"[green]Proposal created:[/green] {escape(proposal_uuid)}")
    console.print(f"  capsule: {escape(capsule_id)}")
    console.print(f"  proposer: {_shown(proposer_subject)}")
    console.print(f"  policy version: {escape(policy_version)}")
    approve = nova_command(
        "nova seal approve",
        proposal_uuid,
        options=[
            ("--capsule-id", capsule_ref),
            ("--key", gap("approver_key.pem")),
            ("--cert", gap("approver_cert.pem")),
            ("--data-dir", data_dir) if data_dir else None,
        ],
    )
    console.print(
        f"  Run [bold]{escape(approve)}[/bold] as a different identity to complete.",
        soft_wrap=True,
    )


@seal_app.command("approve")
@_log_under()
def seal_approve_cmd(
    proposal_uuid: str = typer.Argument(..., help="Proposal UUID to approve"),
    capsule_id: str = typer.Option(
        ..., "--capsule-id", help="Run id of the capsule, or the capsule directory path"
    ),
    key: Path = typer.Option(..., "--key", help="Path to ECDSA P-256 private key PEM"),
    cert: Path = typer.Option(..., "--cert", help="Path to X.509 certificate PEM"),
    db_path: Path | None = typer.Option(None, "--db", help=_DB_UNUSED_HELP),
    data_dir: Path | None = typer.Option(None, "--data-dir", help=_DATA_DIR_HELP),
    ca_bundle: Path | None = typer.Option(None, "--ca-bundle", help=_CA_BUNDLE_HELP),
    insecure_self_signed: bool = typer.Option(
        False, "--insecure-self-signed", help=_INSECURE_HELP
    ),
) -> None:
    """Approve a pending NovaSeal proposal (checker step).

    Fetches the proposal envelope, displays its contents, prompts for
    confirmation, then countersigns and stores the approval DSSE envelope.
    The seal is considered complete after this step.

    Scope: single capsule.

    \b
    Examples:
      nova seal approve <proposal-uuid> --capsule-id <capsule-id> \\
        --key ~/.novafabric/keys/bob.key --cert ~/.novafabric/keys/bob.crt
    """
    require_local_path(data_dir, "--data-dir")
    require_local_path(db_path, "--db")
    capsule_ref = capsule_id  # as typed, for the line to copy
    capsule_id = _run_id_or_exit(capsule_id)
    bundle_store = _bundle_store(data_dir)

    # Fetch proposal
    try:
        proposal_envelope = bundle_store.get_proposal(capsule_id, proposal_uuid)
    except DamagedBundleError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}. Nothing was approved.")
        raise typer.Exit(code=1) from exc
    except BundleNotFoundError:
        err_console.print(
            f"[red]Error:[/red] Proposal not found: capsule={escape(repr(capsule_id))} "
            f"uuid={escape(repr(proposal_uuid))}"
        )
        raise typer.Exit(code=1)

    # Display proposal contents
    try:
        proposal_payload, proposer_subject = verify_promote_envelope(
            proposal_envelope,
            PROPOSAL_PAYLOAD_TYPE,
            trust=_promote_trust(ca_bundle, insecure_self_signed),
        )
    except typer.Exit:
        raise
    except Exception as exc:  # pragma: no cover
        _print_under(
            Text("Error:", style="red") + Text(" Cannot read proposal envelope: "),
            exc,
            to=err_console,
        )
        raise typer.Exit(code=1)

    proposal_pred = signed_object(proposal_payload)
    if proposal_pred is None:
        err_console.print(
            "[red]Error:[/red] the signed proposal is not a JSON object. Nothing was approved."
        )
        raise typer.Exit(code=1)
    if proposal_pred.get("capsule_id") != capsule_id:
        err_console.print(
            "[red]Error:[/red] --capsule-id does not match the proposal. Nothing was approved."
        )
        _print_under(
            Text("  it was signed for: "), repr(proposal_pred.get("capsule_id")), to=err_console
        )
        raise typer.Exit(code=1)

    console.print("\n[bold]Proposal details:[/bold]")
    _print_field("capsule_id", proposal_pred.get("capsule_id"))
    _print_field("justification", proposal_pred.get("justification"))
    _print_field("proposer", proposer_subject)
    _print_field("timestamp", proposal_pred.get("timestamp"))
    _print_field("target_env", proposal_pred.get("target_environment"))
    console.print()

    # Confirm
    if not typer.confirm("Approve this proposal?"):
        console.print("Promotion approval cancelled.")
        raise typer.Exit(code=0)

    # Extract approver subject from cert
    from cryptography.x509 import NameOID, load_pem_x509_certificate
    try:
        cert_obj = load_pem_x509_certificate(read_regular_bytes(cert))
        attrs = cert_obj.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        approver_subject = str(attrs[0].value) if attrs else cert_obj.subject.rfc4514_string()
    except Exception as exc:  # pragma: no cover
        err_console.print(f"[red]Error:[/red] Failed to read certificate: {escape(exc)}")
        raise typer.Exit(code=1)

    # Build and validate approval predicate
    try:
        approval_pred = build_approval_predicate(proposal_envelope, "approved", approver_subject)
    except (ValueError, RecursionError) as exc:
        err_console.print(
            "[red]Error:[/red] the proposal envelope has no canonical JSON (RFC 8785), so an "
            "approval cannot name it. Nothing was approved."
        )
        raise typer.Exit(code=1) from exc

    from novafabric.promote.exceptions import PredicateValidationError
    try:
        validate_predicate("promote_approval_v1.json", approval_pred)
    except PredicateValidationError as exc:  # pragma: no cover
        err_console.print(f"[red]Schema validation error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)

    # Sign
    approval_payload = json.dumps(approval_pred).encode()
    try:
        approval_envelope = sign_promote_envelope(
            approval_payload, APPROVAL_PAYLOAD_TYPE, key, cert
        )
    except Exception as exc:
        err_console.print(f"[red]Signing error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)

    # Store
    try:
        approval_uuid = bundle_store.put_approval(capsule_id, approval_envelope, proposal_uuid)
    except OSError as exc:
        err_console.print(
            f"[red]Error:[/red] The approval could not be stored ({escape(type(exc).__name__)}). "
            "Nothing was approved."
        )
        raise typer.Exit(code=1) from exc

    # Record human approval event in the active capsule, if one is running (fail-open).
    try:
        from novafabric.capture.event_recorder import get_current_recorder
        _recorder = get_current_recorder()
        if _recorder is not None:
            _recorder.record_human_approval(
                approver_id=approver_subject,
                action="approved",
                target_run_id=capsule_id,
                rationale=proposal_pred.get("justification"),
                policy_version=proposal_pred.get("policy_version"),
                # L21: the file put_approval() actually wrote (keyed by proposal).
                seal_bundle_path=str(bundle_store.approval_path(capsule_id, proposal_uuid)),
            )
    except Exception:
        pass  # fail-open: never block the approval workflow

    # Optionally push to Rekor
    from novafabric.promote.rekor_client import maybe_publish
    log_uuid = maybe_publish(approval_envelope)

    console.print(f"[green]Approval recorded:[/green] {escape(approval_uuid)}")
    console.print(f"  capsule: {escape(capsule_id)}")
    console.print(f"  approver: {_shown(approver_subject)}")
    if log_uuid:
        console.print(f"  rekor log:  {escape(log_uuid)}")
    verify = nova_command(
        "nova seal verify",
        capsule_ref,
        options=[("--data-dir", data_dir) if data_dir else None],
    )
    console.print(f"  Run [bold]{escape(verify)}[/bold] to check SoD compliance.", soft_wrap=True)


def _capsule_dir_or_absent(capsule_id: str) -> Path:
    """The capsule *capsule_id* names, or a path that does not exist (verify then fails)."""
    from novafabric._safe_path import capsule_ref_path
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref

    try:
        return resolve_capsule_ref(capsule_id)
    except CapsuleRefError:
        return capsule_ref_path(capsule_id, _nf_paths.default_capsule_dir())


def _run_id_or_exit(capsule_ref: str, *, code: int = 1) -> str:
    """The run id the bundle store keys *capsule_ref* by; exit *code* when it has none.

    A path to a capsule directory gives that capsule's run id, so a proposal made
    with a path is found again by id or by path. A path that names no capsule exits.
    """
    from novafabric.cli._capsule_ref import CapsuleRefError, capsule_run_id

    try:
        return capsule_run_id(capsule_ref)
    except CapsuleRefError as exc:
        err_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=code) from exc


def _capsule_digest_or_exit(capsule_id: str, consequence: str) -> str:
    """SHA-256 of the capsule's ``capsule.yaml``; exit 1 when there is no such capsule."""
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref
    from novafabric.promote.capsule_digest import CapsuleDigestError, capsule_content_digest

    try:
        return capsule_content_digest(resolve_capsule_ref(capsule_id))
    except (CapsuleRefError, CapsuleDigestError) as exc:
        err_console.print(f"[red]Error:[/red] {escape(exc)} — {escape(consequence)}.")
        raise typer.Exit(code=1) from exc


def _refuse_stale_evidence_or_exit(capsule_id: str, digest_hex: str) -> None:
    """Exit 1 when the evidence files are not those capsule.yaml lists.

    ``seal verify`` reads the files again, so such a proposal could be approved and
    never pass.
    """
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref
    from novafabric.promote.capsule_digest import (
        CapsuleDigestError,
        check_evidence_files,
        read_signed_manifest,
    )

    try:
        capsule_dir = resolve_capsule_ref(capsule_id)
        manifest = read_signed_manifest(capsule_dir)
    except (CapsuleRefError, CapsuleDigestError) as exc:
        err_console.print(f"[red]Error:[/red] {escape(exc)} — nothing was proposed.")
        raise typer.Exit(code=1) from exc
    if hashlib.sha256(manifest).hexdigest() != digest_hex:
        err_console.print(
            "[red]Error:[/red] capsule.yaml changed while it was read — nothing was proposed."
        )
        raise typer.Exit(code=1)
    failure = check_evidence_files(capsule_dir, manifest, digest_of="capsule.yaml").failure
    if failure is not None:
        err_console.print(
            f"[red]Error:[/red] {escape(failure)} — nothing was proposed. If a `nova redact` "
            "of an earlier release rewrote them, run `nova redact` on the capsule again: it "
            "lists again the files its redaction proof accounts for. It does not repair what "
            "another command rewrote (see the upgrade guide, v0.128.0).",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)


def _policy_bypass_limit(db_path: Path | None) -> float | None:
    """The latest stored policy's bypass limit in hours, or None when none can be read.

    An unusable store does not stop a bypass here (``seal verify`` decides whether
    it counts), and a missing one is not created.
    """
    from novafabric.promote.policy_location import (  # noqa: PLC0415
        PolicyDbLocationError,
        default_policy_db,
    )
    from novafabric.promote.predicates import stored_bypass_limit_hours  # noqa: PLC0415

    try:
        path = db_path if db_path is not None else default_policy_db()
        if not path.is_file():
            return None
        store = PolicyStore(path)
        try:
            return stored_bypass_limit_hours(store.get_latest())
        finally:
            store.close()
    except (PolicyDbLocationError, PolicyNotFoundError, OSError, sqlite3.Error) as exc:
        err_console.print(f"[yellow]Note:[/yellow] {escape(str(exc))}")
        return None


def _parse_duration_hours(duration: str) -> int:
    """Parse e.g. '24h' → 24, '7d' → 168. Raises ValueError on bad format."""
    m = re.fullmatch(r"(\d+)(h|d)", duration.strip().lower())
    if not m:
        raise ValueError(f"Invalid duration {duration!r}; expected e.g. '24h' or '7d'")
    n, unit = int(m.group(1)), m.group(2)
    return n if unit == "h" else n * 24


@seal_app.command("verify")
@_log_under()
def seal_verify_cmd(
    capsule_id: str = typer.Argument(
        ..., help="Run id of the capsule to verify, or the capsule directory path"
    ),
    offline: bool = typer.Option(False, "--offline", help="Skip network checks"),
    db_path: Path | None = typer.Option(
        None, "--db", parser=policy_db_to_read, metavar="PATH", help=_DB_HELP
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help=_DATA_DIR_HELP),
    ca_bundle: Path | None = typer.Option(None, "--ca-bundle", help=_CA_BUNDLE_HELP),
    insecure_self_signed: bool = typer.Option(
        False, "--insecure-self-signed", help=_INSECURE_HELP
    ),
) -> None:
    """Verify the full NovaSeal chain including proposer and approver signatures.

    Runs the five-check SoD (Separation of Duties) verification, then hashes again
    the files listed in the capsule.yaml's evidence_digests. A capsule.yaml that
    lists no files is reported as "evidence files: not checked".

    Scope: single capsule.

    \b
    Examples:
      nova seal verify <capsule-id> --ca-bundle /etc/novaseal/promote-ca.pem
      nova seal verify <capsule-id> --insecure-self-signed   # development only

    Exit codes:
      0  — all checks passed
      2  — the --ca-bundle cannot be read, or the policy database is not one
      3  — proposer not in policy, untrusted signer, or no trust root configured
      4  — approver not in policy
      5  — proposal_digest mismatch
      6  — self-approval prohibited
      7  — timestamp ordering violation
      8  — missing approval bundle, or the approver signed decision=rejected
      9  — missing proposal bundle
      10 — the capsule does not exist (also: a path that names no capsule), or is
           not the one that was proposed (its capsule.yaml changed since, or the
           proposal signed a hash of the id), or an evidence file it lists was
           changed or removed
      11 — the proposal or approval bundle file is damaged and cannot be read
    """
    require_local_path(data_dir, "--data-dir")
    require_local_path(db_path, "--db")
    capsule_dir = _capsule_dir_or_absent(capsule_id)
    capsule_id = _run_id_or_exit(capsule_id, code=10)
    policy_db = _policy_db(db_path)
    require_sqlite_database(policy_db, what="policy database")
    policy_store = PolicyStore(policy_db, read_only=True)
    bundle_store = _bundle_store(data_dir)

    trust = _promote_trust(ca_bundle, insecure_self_signed)
    result = verify_sod(
        capsule_id, policy_store, bundle_store, offline=offline, trust=trust,
        capsule_dir=capsule_dir,
    )
    replaced = replaced_decisions(capsule_id, bundle_store, trust=trust)

    if result.passed:
        console.print("[green]SoD verification passed[/green]")
        if result.bypass_used:
            console.print("[yellow]  (bypass active — SoD checks skipped)[/yellow]")
        if result.evidence_checked:
            console.print("  evidence files: match the signed capsule.yaml")
        elif result.evidence_not_checked:
            console.print(
                f"[yellow]  evidence files: not checked ({escape(result.evidence_not_checked)})"
                "[/yellow]",
                soft_wrap=True,
            )
        if result.target_environment:
            _print_under(
                Text("  signed for environment: "), result.target_environment, to=console
            )
        _print_replaced(replaced)
        raise typer.Exit(code=0)
    else:
        _print_under(
            Text("SoD verification failed:", style="red") + Text(" "),
            result.message,
            to=err_console,
        )
        _print_replaced(replaced)
        sys.exit(result.exit_code)


def _print_replaced(replaced: list[ReplacedDecision]) -> None:
    """Name the approvals a later one replaced; they do not change the result."""
    for kept in replaced:
        if kept.decision is None:
            what = (
                "not established (the file is damaged, its signer is not trusted, or it was "
                "signed for another proposal)"
            )
        else:
            what = kept.decision
        # What the signer or a file name chose is never on a line that the terminal wraps.
        console.print(
            f"  replaced approval {_shown(kept.approval_uuid or 'without an id')}: {_shown(what)}",
            highlight=False, soft_wrap=True,
        )
        _print_under(Text("    proposal:   "), kept.proposal_uuid, to=console)
        if kept.decision is not None:
            _print_under(Text("    signed by:  "), kept.approver_subject, to=console)
            _print_under(Text("    signed at:  "), kept.timestamp, to=console)


@seal_app.command("bypass")
def seal_bypass_cmd(
    capsule_id: str = typer.Argument(
        ..., help="Run id of the capsule to bypass SoD for, or the capsule directory path"
    ),
    reason: str = typer.Option(..., "--reason", "-r", help="Bypass reason (≥50 chars)"),
    duration: str = typer.Option(
        "24h", "--duration", help="Validity window: e.g. 24h, 7d (max 168h)"
    ),
    key: Path = typer.Option(..., "--key", help="ECDSA P-256 private key PEM"),
    cert: Path = typer.Option(..., "--cert", help="X.509 certificate PEM"),
    target_env: str = typer.Option(
        "production", "--target-env", help="Target environment the bypass applies to"
    ),
    notify: list[str] = typer.Option(
        [],
        "--notify",
        help=(
            "Address to notify (repeatable). Signed into the bypass as mailto:<addr> "
            "and passed to the configured channel's receiver to relay; NovaFabric "
            "itself sends no email."
        ),
    ),
    db_path: Path | None = typer.Option(
        None, "--db", parser=policy_db_to_read, metavar="PATH", help=_DB_BYPASS_HELP
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help=_DATA_DIR_HELP),
) -> None:
    """Create a time-limited bypass of the maker-checker SoD requirement.

    The bypass is signed with the operator's key and stored locally.
    Use sparingly — every bypass creates a permanent audit trail.

    A --duration longer than the latest promotion policy's
    bypass_valid_duration_hours is refused (exit 1): seal verify would ignore it.
    When no policy can be read, the bypass is created with a warning.

    Fail closed: the bypass is stored only after its seal.bypass.create entry is
    in the hash-chained audit log. If that entry cannot be written, the bypass is
    refused, nothing is stored, and the command exits 1. If the bundle cannot be
    stored after that entry was written, a seal.bypass.abort entry withdraws it and
    the command exits 1.

    The signed predicate records the notification channels configured at signing
    time (notification_status pending or not_configured, never sent); delivery
    follows and its outcome is the seal.bypass.notify audit entry.
    """
    require_local_path(data_dir, "--data-dir")
    require_local_path(db_path, "--db")
    from datetime import UTC, datetime, timedelta

    from cryptography.x509 import NameOID, load_pem_x509_certificate

    from novafabric.promote.exceptions import BypassRefusedError, PredicateValidationError
    from novafabric.promote.predicates import (
        BYPASS_PAYLOAD_TYPE,
        build_bypass_predicate,
        bypass_notification_fields,
        sign_promote_envelope,
        validate_predicate,
    )
    from novafabric.promote.rekor_client import maybe_publish

    # Validate reason length
    if len(reason) < 50:
        err_console.print(
            f"[red]Error:[/red] --reason must be at least 50 characters (got {len(reason)})"
        )
        raise typer.Exit(code=1)

    # Parse and validate duration
    try:
        hours = _parse_duration_hours(duration)
    except ValueError as exc:
        err_console.print(f"[red]Error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)
    if hours > 168:
        err_console.print("[red]Error:[/red] --duration cannot exceed 168h (7 days)")
        raise typer.Exit(code=1)
    max_hours = _policy_bypass_limit(db_path)
    if max_hours is None:
        err_console.print(
            "[yellow]Warning:[/yellow] no promotion policy could be read, so --duration "
            "was not checked against it. nova seal verify applies the policy's limit."
        )
    elif hours > max_hours:
        err_console.print(
            f"[red]Error:[/red] --duration is {escape(hours)}h but the latest promotion policy "
            f"allows a bypass of at most {escape(max_hours)}h; nova seal verify would ignore it. "
            "No bypass was created."
        )
        raise typer.Exit(code=1)

    # Extract signer subject from cert
    try:
        cert_obj = load_pem_x509_certificate(read_regular_bytes(cert))
        attrs = cert_obj.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        authorized_by = str(attrs[0].value) if attrs else cert_obj.subject.rfc4514_string()
    except Exception as exc:
        err_console.print(f"[red]Error:[/red] Failed to read certificate: {escape(exc)}")
        raise typer.Exit(code=1)

    now = datetime.now(UTC)
    valid_until = now + timedelta(hours=hours)
    valid_until_str = valid_until.isoformat()

    capsule_digest_hex = _capsule_digest_or_exit(capsule_id, "no bypass was created")
    capsule_ref = capsule_id  # as typed, for the line to copy
    capsule_id = _run_id_or_exit(capsule_id)

    # The store's channels are what put_bypass delivers to: sign that configuration
    # (pending / not_configured), never a claimed "sent" (review r6).
    bundle_store = _bundle_store(data_dir)
    notification = bypass_notification_fields(
        bundle_store.notification_channels(), list(notify)
    )
    if notify and notification["notification_status"] == "not_configured":
        err_console.print(
            "[yellow]Warning:[/yellow] --notify addresses are recorded, but NovaFabric "
            "sends no email and no notification channel is configured. Set "
            "NOVA_BYPASS_NOTIFY_WEBHOOK (or NOVA_BYPASS_NOTIFY_FILE) to relay them."
        )

    predicate = build_bypass_predicate(
        capsule_id=capsule_id,
        capsule_digest_hex=capsule_digest_hex,
        target_environment=target_env,
        bypass_reason=reason,
        bypass_authorized_by=authorized_by,
        valid_until=valid_until_str,
        notification_sent_to=notification["notification_sent_to"],
        notification_status=notification["notification_status"],
        issued_at=now.isoformat(),
    )

    try:
        validate_predicate("promote_bypass_v1.json", predicate)
    except PredicateValidationError as exc:
        err_console.print(f"[red]Schema validation error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)

    payload = json.dumps(predicate).encode()
    try:
        envelope = sign_promote_envelope(payload, BYPASS_PAYLOAD_TYPE, key, cert)
    except Exception as exc:
        err_console.print(f"[red]Signing error:[/red] {escape(exc)}")
        raise typer.Exit(code=1)

    try:
        bypass_uuid = bundle_store.put_bypass(
            capsule_id,
            envelope,
            valid_until_str,
            actor="cli-user",
            surface="cli",
            authorized_by=authorized_by,
            recipients=[f"mailto:{r}" for r in notify],
        )
    except BypassRefusedError as exc:
        err_console.print(f"[red]Error:[/red] {escape(exc)}")
        raise typer.Exit(code=1) from None

    # Record bypass event in the active capsule, if one is running (fail-open).
    try:
        from novafabric.capture.event_recorder import get_current_recorder
        _bypass_recorder = get_current_recorder()
        if _bypass_recorder is not None:
            _bypass_recorder.record_human_approval(
                approver_id=authorized_by,
                action="bypassed",
                target_run_id=capsule_id,
                rationale=reason,
                policy_version=None,
                # L21: the file put_bypass() actually wrote.
                seal_bundle_path=str(bundle_store.bypass_path(capsule_id, bypass_uuid)),
            )
    except Exception:
        pass  # fail-open: never block the bypass workflow

    # Optionally push to Rekor
    log_uuid = maybe_publish(envelope)

    console.print(f"[green]Bypass created:[/green] {escape(bypass_uuid)}")
    console.print(f"  capsule:     {escape(capsule_id)}")
    console.print(f"  authorized:  {_shown(authorized_by)}")
    console.print(f"  valid until: {escape(valid_until_str)}")
    if log_uuid:
        console.print(f"  rekor log:   {escape(log_uuid)}")
    verify = nova_command(
        "nova seal verify",
        capsule_ref,
        options=[
            ("--data-dir", data_dir) if data_dir else None,
            ("--db", db_path) if db_path else None,
        ],
    )
    console.print(
        "\n[yellow]Warning:[/yellow] Bypasses are permanently audited. "
        f"Run [bold]{escape(verify)}[/bold] to confirm bypass is active.",
        soft_wrap=True,
    )


@seal_app.command("migrate-bundles")
def seal_migrate_bundles_cmd(
    apply: bool = typer.Option(False, "--apply", help="Copy them; else only list them."),
) -> None:
    """Copy seal bundles from older locations into the directory nova seal writes.

    With NOVAFABRIC_HOME unset, earlier releases kept proposals, approvals and bypasses
    under ~/.novafabric (server, dashboard) and ~/.local/share/novafabric (command line).
    They are still read from there; this copies them into the default data directory.

    A preview unless --apply is given. Files are copied: none is moved, deleted or
    overwritten, and symbolic links are not followed.

    \b
    Examples:
      nova seal migrate-bundles
      nova seal migrate-bundles --apply

    Exit codes: 0 nothing is left for you to do; 1 a file could not be copied (a different
    file is already there, a symbolic link, or a read or write error).
    """
    from novafabric.capsule._manifest_write import SealedCapsuleError  # noqa: PLC0415
    from novafabric.promote.state_migration import migrate  # noqa: PLC0415

    target = _nf_paths.seal_data_dir()
    try:
        items = migrate(target, _nf_paths.seal_fallback_data_dirs(target), apply=apply)
    except SealedCapsuleError as exc:
        err_console.print(f"Error: {exc}", markup=False, soft_wrap=True)
        raise typer.Exit(code=1) from exc

    words = {
        "copy": "copied" if apply else "would copy",
        "conflict": "conflict, a different file is already there",
        "link": "not copied, a symbolic link",
        "error": "not copied",
    }
    for item in items:
        reason = f" ({item.reason})" if item.reason else ""
        console.print(
            f"{words[item.status]}{reason}: {item.source} -> {item.target}",
            markup=False,
            soft_wrap=True,
        )
    copied = sum(item.status == "copy" for item in items)
    if not copied:
        console.print(f"Nothing to copy into {target}.", markup=False, soft_wrap=True)
    elif apply:
        console.print(
            f"Copied {copied} file(s) into {target}. The originals were not changed.",
            markup=False,
            soft_wrap=True,
        )
    else:
        console.print(
            f"{copied} file(s) to copy into {target}. Nothing was written; add --apply.",
            markup=False,
            soft_wrap=True,
        )
    if any(item.status != "copy" for item in items):
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# log sub-app
# ---------------------------------------------------------------------------

log_app = typer.Typer(help="Merkle log operations", no_args_is_help=True)
seal_app.add_typer(log_app, name="log")


@log_app.command("verify")
def log_verify_cmd(
    db: str | None = typer.Option(
        None,
        "--db",
        help=(
            "Merkle log path (SQLite) or postgresql:// DSN (Postgres, requires the "
            "seal-postgres extra). Defaults to NOVAFABRIC_SEAL_DB_PATH env var, then "
            "merkle_db in novaseal.yaml, then $NOVAFABRIC_HOME/novaseal-merkle.db — "
            "the same log capture seals into."
        ),
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show all leaf details"),
    full: bool = typer.Option(
        False,
        "--full",
        help=(
            "Also re-hash every stored entry (Postgres; SQLite always does). "
            "Default: entry re-hash sampled. The root is recomputed from every "
            "leaf either way."
        ),
    ),
    consistency: int | None = typer.Option(
        None,
        "--consistency",
        help=(
            "Also emit + verify a consistency proof from this older tree size to the "
            "current head (ADR-0041 v0.2). Append-only only with --old-root."
        ),
    ),
    old_root: str | None = typer.Option(
        None,
        "--old-root",
        help=(
            "With --consistency N: the root at size N as published or anchored "
            "earlier (hex). Without it the old root is the log's own stored head, "
            "which a rewritten log rewrites too — internal consistency only."
        ),
    ),
) -> None:
    """Verify the internal consistency of the Merkle log.

    Supports both SQLite (default) and Postgres backends. The log must exist:
    verification never creates one (a mistyped --db used to create an empty log
    and print OK). A SQLite log is opened read-only.

    With --consistency N --old-root ROOT, proves the current head is an
    append-only extension of the tree whose root at size N was ROOT. ROOT must
    come from outside this log — a tree head you published, witnessed or
    anchored earlier. Without --old-root the check uses the log's own stored
    head at N, which proves internal consistency only: a log rewritten together
    with its stored heads passes it.

    Verification recomputes the Merkle root of every size from the stored
    leaf hashes on every run, so a clean result trusts nothing it did not
    re-derive. The cost grows slightly faster than the log (N log N).
    Schedule it as an audit for a log of a million entries. There is no
    faster, weaker mode (ADR-0268).

    Exit codes:
      0 — log is consistent (or empty)
      1 — consistency errors found
      2 — consistency proof failed (--consistency), --old-root without --consistency,
          the log cannot be read, or novaseal.yaml cannot be used, so its place is unknown
      3 — no log exists at that location (nothing was created)
    """
    from novafabric.trust.novaseal.config import SealConfigError, resolve_merkle_db_uri
    from novafabric.trust.novaseal.log_location import is_postgres_dsn, redact_location
    from novafabric.trust.novaseal.merkle import (
        MerkleError,
        PostgresMerkleLog,
        open_existing_merkle_log,
        verify_consistency_proof,
    )

    if old_root is not None and consistency is None:
        err_console.print("[red]Error:[/red] --old-root needs --consistency N")
        raise typer.Exit(code=2)
    try:
        resolved_db = db if db is not None else resolve_merkle_db_uri()
    except SealConfigError as exc:
        err_console.print(
            f"[red]Error:[/red] no log was checked: {escape(str(exc))}. Fix the file, or name "
            "the log with --db.",
            soft_wrap=True,
        )
        raise typer.Exit(code=2) from None
    # Review cli-b-05: verification must never create a log (ADR-0297 S2).
    try:
        merkle_log = open_existing_merkle_log(
            resolved_db, read_only=not is_postgres_dsn(str(resolved_db))
        )
    except (MerkleError, sqlite3.DatabaseError) as exc:
        err_console.print(
            f"[red]Error:[/red] the Merkle log at {escape(redact_location(resolved_db))} "
            f"cannot be read: {escape(str(exc))}"
        )
        raise typer.Exit(code=2) from exc
    if merkle_log is None:
        err_console.print(
            f"[red]Error:[/red] no Merkle log at {escape(redact_location(resolved_db))} "
            "— nothing to verify, and nothing was created"
        )
        raise typer.Exit(code=3)
    backend = "postgres" if isinstance(merkle_log, PostgresMerkleLog) else "sqlite"
    if isinstance(merkle_log, PostgresMerkleLog):
        result = merkle_log.verify_consistency(full=full)
    else:
        result = merkle_log.verify_consistency()

    # Never print a DSN's password (audit H2).
    console.print(
        f"Merkle log: {escape(redact_location(resolved_db))}  \\[backend: {escape(backend)}]"
    )
    console.print(f"  Leaves:      {escape(result.leaf_count)}")
    console.print(f"  Root version: v{escape(result.root_version)}  (ADR-0313)")
    if result.root_hash:
        console.print(f"  Root hash:   {escape(result.root_hash[:32])}…")
    elif result.leaf_count:
        console.print("  Root hash:   (none: an entry has an unreadable hash)")
    else:
        console.print("  Root hash:   (empty)")
    status = (
        "[green]OK[/green]"
        if result.consistent
        else f"[red]FAILED ({len(result.errors)} error(s))[/red]"
    )
    console.print(f"  Consistency: {status}")

    if result.errors:
        console.print("\n[red]Errors:[/red]")
        for e in result.errors:
            console.print(f"  {escape(e)}")
        raise typer.Exit(code=1)

    if consistency is not None:
        from novafabric.trust.novaseal.merkle import MerkleError

        try:
            proof = merkle_log.consistency_proof(consistency)
        except MerkleError as exc:
            console.print(f"\n[red]Consistency proof error:[/red] {escape(exc)}")
            raise typer.Exit(code=2) from exc
        # Review cli-b-06: the stored head is rewritten with the leaves, so only an
        # old root obtained outside this log makes the proof an append-only proof.
        independent = old_root is not None
        claimed_old = (
            old_root.strip().lower()
            if old_root is not None
            else merkle_log.root_at_size(consistency) or str(proof["old_root"])
        )
        new_root = result.root_hash
        # ADR-0313: each root is compared together with its tree size.
        ok = verify_consistency_proof(
            proof, claimed_old, new_root, old_size=consistency, new_size=result.leaf_count
        )
        label = "Append-only proof" if independent else "Consistency proof"
        console.print(
            f"\n  {label} {consistency} → {result.leaf_count}: "
            + ("[green]OK[/green]" if ok else "[red]FAILED[/red]")
        )
        if not independent:
            console.print(
                "    [yellow]internal consistency only[/yellow]: the old root is this "
                "log's own stored head; pass --old-root with a head published earlier "
                "to prove append-only"
            )
        old_root = claimed_old
        console.print(
            f"    scheme:    {escape(proof['scheme'])}"
        )
        console.print(f"    old root:  {escape(old_root[:32])}…")
        if "path" in proof:
            console.print(f"    proof size: {len(proof['path'])} hashes (RFC 9162 path)")
        else:
            console.print(
                f"    proof size: {len(proof['old_parts'])} + "
                f"{len(proof['tail_parts'])} subtree hashes"
            )
        if not ok:
            raise typer.Exit(code=2)

    raise typer.Exit(code=0)


ratchet_app = typer.Typer(
    help=(
        "Forward-secure per-node signing key ratchet (experimental, ADR-0089). "
        "Opt-in; the static-key signing path remains the default."
    ),
    no_args_is_help=True,
)
seal_app.add_typer(ratchet_app, name="ratchet")


@ratchet_app.command("init")
def ratchet_init_cmd(
    node_id: str = typer.Option(..., "--node-id", help="Stable node identifier"),
) -> None:
    """Provision epoch-0 ratchet state for this node.

    Scope: local ratchet state under NOVAFABRIC_HOME/seal/ratchet.

    \b
    Examples:
      nova seal ratchet init --node-id node-a
    """
    from novafabric.trust.novaseal.ratchet import RatchetError, init_ratchet

    try:
        state = init_ratchet(node_id)
    except RatchetError as exc:
        console.print(f"[red]✗[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]✓[/green] Ratchet initialised for node {escape(state.node_id)} "
        f"(epoch {escape(state.epoch)})"
    )


@ratchet_app.command("rotate")
def ratchet_rotate_cmd(
    node_id: str = typer.Option(..., "--node-id", help="Stable node identifier"),
) -> None:
    """Advance to the next signing epoch; erase the previous chain key.

    Best-effort secure erase (overwrite + delete) — see ADR-0089 for the
    honest limits on journaling filesystems and SSDs.

    One entry goes to the audit log first; if it cannot, nothing is rotated.

    Scope: local ratchet state under NOVAFABRIC_HOME/seal/ratchet.

    \b
    Examples:
      nova seal ratchet rotate --node-id node-a
    """
    from novafabric.trust.novaseal.ratchet import RatchetError, rotate

    try:
        state = rotate(node_id, actor="cli-user")
    except RatchetError as exc:
        console.print(f"[red]✗[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]✓[/green] Rotated node {escape(state.node_id)} to epoch {escape(state.epoch)}; "
        "previous chain key erased (best-effort)"
    )


@ratchet_app.command("status")
def ratchet_status_cmd(
    node_id: str = typer.Option(..., "--node-id", help="Stable node identifier"),
) -> None:
    """Show the node's current epoch and registry history.

    Scope: local ratchet state under NOVAFABRIC_HOME/seal/ratchet.

    \b
    Examples:
      nova seal ratchet status --node-id node-a
    """
    from novafabric.trust.novaseal.ratchet import (
        EpochRegistry,
        RatchetError,
        load_state,
    )

    try:
        state = load_state(node_id)
        records = EpochRegistry().records(node_id)
    except RatchetError as exc:
        console.print(f"[red]✗[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    console.print(f"node:    {escape(state.node_id)}")
    console.print(f"epoch:   {escape(state.epoch)}")
    console.print(f"rotated: {escape(str(state.rotated_at))}")
    console.print(f"registry epochs: {escape([r.epoch for r in records])}")
