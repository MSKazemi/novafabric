"""``nova evidence`` — completeness, criterion bindings, re-performance.

Experimental (ADR-0087, gap-008).  All three verbs work fully offline; the
signed variants use the same local Ed25519 key as ``nova export-evidence``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Optional, get_args

if TYPE_CHECKING:
    from novafabric.evidence.replay_attestation import LedgerRef
    from novafabric.trust.ledger._checkpoint import CheckpointRecord

import typer
from rich.console import Console

from novafabric._bounded_read import read_regular_bytes
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._oneline import printable
from novafabric._paths import default_capsule_dir, default_replays_dir
from novafabric._safe_path import publish_text
from novafabric.audit import resolve_audit_log_path
from novafabric.capsule._manifest_write import sealed_capsule_containing
from novafabric.cli._capsule_check import require_readable_capsule, say_seal_finding
from novafabric.cli._capsule_ref import (
    CapsuleRefError,
    UnfinishedCapsuleRefError,
    resolve_capsule_ref,
)
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._sealed_output import check_chosen_output
from novafabric.cli.evidence_k8s_audit import k8s_audit_app
from novafabric.cli.evidence_runai import runai_app
from novafabric.compliance.export._seal_guard import (
    ReportSeal,
    StrictCoverageError,
    broken_seal,
    note_removed_seal_not_checked,
    refuse_uncovered,
)
from novafabric.evidence.admissibility import (
    Custodian,
    admissibility_block,
    reverify_admissibility,
)
from novafabric.evidence.binding import attest_bindings, build_bindings
from novafabric.evidence.completeness import (
    attest_completeness,
    compute_completeness,
    compute_coverage,
)
from novafabric.evidence.intoto import CapsuleManifestMissingError
from novafabric.evidence.reperformance import (
    NotAttestableError,
    ReperformanceAttestation,
    build_reperformance_attestation,
    sign_reperformance,
)
from novafabric.evidence.sample_index import (
    build_sample_index,
    decode_predicate,
    verify_sample_index,
)
from novafabric.evidence.selection import SelectionError
from novafabric.evidence.signing import LocalSigner

console = Console(emoji=False)


def _write_output(path: Path, text: str, *, chosen: bool = True) -> None:
    """Write *text* to *path*, creating parent directories.

    `-o some/new/dir/file.json` previously crashed with FileNotFoundError. *chosen*
    is ``False`` for a name this command made: nothing is written through a link there.
    """
    publish_text(path, text, chosen=chosen, encoding=None, parents=True)

evidence_app = typer.Typer(
    help=(
        "Audit-grade evidence operations: completeness assertion, "
        "criterion-evidence bindings, re-performance attestation "
        "(experimental, ADR-0087)."
    ),
    no_args_is_help=True,
)
evidence_app.add_typer(runai_app, name="runai")
evidence_app.add_typer(k8s_audit_app, name="k8s-audit")


class AttestReplayMode(str, Enum):
    mocked = "mocked"
    forensic = "forensic"
    semantic = "semantic"
    exact = "exact"


_KeyOpt = Annotated[
    Optional[Path],
    typer.Option(
        "--key",
        help="PEM-encoded ed25519 private key; when given, output is DSSE-signed",
    ),
]
_OutOpt = Annotated[
    Optional[Path],
    typer.Option("--output", "-o", help="Output file (default: stdout / cwd)"),
]


def _run_id(capsule_dir: Path) -> str:
    """The ``run_id`` of ``capsule.yaml``; the folder name, with a note, when it names none."""
    from novafabric._bounded_yaml import YamlLimitError  # noqa: PLC0415
    from novafabric.kg.capsule_ingest import _manifest, recorded_run_id  # noqa: PLC0415

    try:
        manifest = _manifest(capsule_dir)
        # ``!!binary``: its str() is b'...', which names no run.
        binary = isinstance(manifest, dict) and isinstance(manifest.get("run_id"), bytes)
        run_id = None if binary else recorded_run_id(capsule_dir)
    except YamlLimitError:  # refused as a manifest: it names no run here
        run_id = None
    if run_id is None:
        name = capsule_dir.resolve().name
        typer.echo(
            f"Note: the capsule.yaml of {printable(name)} names no run_id; "
            "its folder name is used as the run id.",
            err=True,
        )
        return name
    return run_id


def _resolve_capsule(ref: str) -> Path:
    """Resolve a run_id or a capsule path to a valid capsule directory."""
    try:
        return resolve_capsule_ref(ref, capsule_dir=default_capsule_dir())
    except UnfinishedCapsuleRefError as exc:
        console.print(str(exc), style="red", markup=False, soft_wrap=True)
        raise typer.Exit(code=1) from None
    except CapsuleRefError:
        console.print(f"[red]Not a valid capsule (path or run_id): {safe(ref)}[/red]")
        raise typer.Exit(code=1) from None


def _require_covered(capsule_dir: Path) -> None:
    """Refuse to attest a capsule holding anything its seal does not cover (exit 1).

    A broken seal is refused too (exit 2, by the CLI). A never-sealed capsule passes.
    """
    try:
        refuse_uncovered(capsule_dir, attesting=True)
    except StrictCoverageError as exc:
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc


def _say_broken_seal(capsule_dir: Path) -> ReportSeal:
    """What an unsigned report says about a seal that does not verify, also on stderr."""
    seal = broken_seal(capsule_dir)
    if seal.broken:
        say_seal_finding(
            capsule_dir, seal.reason, files_differ=seal.status == "digest_mismatch"
        )
    else:
        note_removed_seal_not_checked(capsule_dir)
    return seal


def _require_anchorable(
    capsule_dir: Path, signer: LocalSigner, root_public_pem: bytes | None = None
) -> None:
    """Refuse, before anything is signed, an ``--anchor`` that could not be honest.

    It would break the seal, or chain lines *signer* did not sign. The lines are checked
    against the operator root (``--root-pubkey``) when one is given.
    """
    from novafabric.trust.ledger._anchor import (  # noqa: PLC0415
        SealedLedgerError,
        UnsignedAttestationLineError,
        operator_root,
        refuse_linked_outputs,
        refuse_rewriting_sealed_files,
        require_current_key,
        require_writable_ledger,
        verify_attestation_lines,
    )

    try:
        root = operator_root(root_public_pem, signer)
        refuse_linked_outputs(capsule_dir)
        refuse_rewriting_sealed_files(capsule_dir, appending=True)
        require_writable_ledger(capsule_dir, appending=True)
        # With or without a root: the line --anchor appends must be one the ledger accepts.
        require_current_key(verify_attestation_lines(capsule_dir, root), signer.public_pem)
    except (SealedLedgerError, UnsignedAttestationLineError, ValueError) as exc:
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc


def _load_signer(key: Path) -> LocalSigner:
    try:
        return LocalSigner(key)
    except (OSError, ValueError) as exc:
        console.print(f"[red]Failed to load signing key:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc


@evidence_app.command("completeness")
def evidence_completeness_cmd(
    capsule: Annotated[str, typer.Argument(help="Run ID or capsule directory")],
    key: _KeyOpt = None,
    output: _OutOpt = None,
    coverage: Annotated[
        bool,
        typer.Option(
            "--coverage",
            help="Report each stream as observed, missing, unsupported or unknown "
            "(experimental; not signed, so not with --key).",
        ),
    ] = False,
    mlflow_run: Annotated[
        Optional[str],
        typer.Option(
            "--mlflow-run",
            help="With --coverage: also compare the capsule with this MLflow run "
            "(experimental; reads --mlflow-uri, needs the mlflow package).",
        ),
    ] = None,
    mlflow_uri: Annotated[
        Optional[str],
        typer.Option(
            "--mlflow-uri",
            help="Tracking server of --mlflow-run. MLFLOW_TRACKING_URI is not read.",
        ),
    ] = None,
) -> None:
    """Compute (and optionally attest) the capsule completeness assertion.

    Declares per-stream event counts, drop counters, capture level, time
    window, and active hooks — so "no events" is distinguishable from
    "not captured".

    It is an account of what is there, not a check: exit code 0 does not say
    that the evidence is sound. A seal that does not verify is reported on
    stderr and as seal_status in the unsigned JSON; with --key nothing is signed.

    Scope: single capsule.

    \b
    Examples:
      nova evidence completeness 01HX...
      nova evidence completeness path/to/capsule --key ed25519.pem -o completeness.intoto.json
      nova evidence completeness 01HX... --coverage --mlflow-run ID --mlflow-uri URI
    """
    if (mlflow_run is None) != (mlflow_uri is None) or (mlflow_run and not coverage):
        console.print("[red]✗[/red] --mlflow-run needs --mlflow-uri and --coverage.")
        raise typer.Exit(code=2)
    if coverage and key is not None:
        console.print("[red]✗[/red] --coverage is not signed; drop --key.")
        raise typer.Exit(code=2)
    capsule_dir = _resolve_capsule(capsule)
    # --coverage reports what is missing, so it runs on a damaged capsule. An empty
    # manifest with --key is refused below, by the signer's own message.
    if not coverage and (key is None or (capsule_dir / "capsule.yaml").stat().st_size):
        require_readable_capsule(
            capsule_dir, "nova evidence completeness", seal_checked=True
        )
    if coverage:
        report = compute_coverage(capsule_dir, run_id=_run_id(capsule_dir))
        # Added only when there is something to say, so the plain report keeps its shape.
        document = report.model_dump(mode="json") | _say_broken_seal(capsule_dir).fields()
        if mlflow_run is not None:
            from novafabric.interop.mlflow_compare import compare_run  # noqa: PLC0415
            from novafabric.interop.mlflow_link import MlflowLinkError  # noqa: PLC0415

            try:
                compared = compare_run(capsule_dir, mlflow_run, tracking_uri=mlflow_uri)
            except MlflowLinkError as exc:
                console.print(f"[red]✗[/red] Not compared with MLflow: {safe(exc)}")
                raise typer.Exit(code=2) from exc
            document["mlflow"] = compared.model_dump(mode="json")
        payload = json.dumps(document, indent=2, ensure_ascii=False)
        if output:
            _write_output(output, payload + "\n")
            console.print(f"Wrote coverage report to {safe(output)}")
        else:
            typer.echo(payload)
        return
    assertion = compute_completeness(capsule_dir, run_id=_run_id(capsule_dir))
    if key is None:
        # Beside the assertion, never in it: a signed one has no such fields.
        document = assertion.model_dump(mode="json") | _say_broken_seal(capsule_dir).fields()
        payload = json.dumps(document, indent=2, ensure_ascii=False)
        if output:
            _write_output(output, payload + "\n")
            console.print(f"Wrote unsigned assertion to {safe(output)}")
        else:
            typer.echo(payload)
        return
    _require_covered(capsule_dir)
    try:
        envelope = attest_completeness(capsule_dir, assertion, _load_signer(key))
    except CapsuleManifestMissingError as exc:
        console.print(f"[red]✗[/red] {safe(exc)} — nothing was signed.")
        raise typer.Exit(code=1) from exc
    path = output or Path("completeness.intoto.json")
    if output is None:  # a named --output is checked for every command
        check_chosen_output(path)
    _write_output(path, json.dumps(envelope, indent=2) + "\n", chosen=output is not None)
    console.print(f"[green]✓[/green] Signed completeness attestation: {safe(path)}")


@evidence_app.command("bind")
def evidence_bind_cmd(
    capsule: Annotated[str, typer.Argument(help="Run ID or capsule directory")],
    profile: Annotated[
        str,
        typer.Option(
            "--profile",
            help="Audit profile id (e.g. eu-ai-act-high-risk, nist-ai-rmf) or path",
        ),
    ],
    key: _KeyOpt = None,
    output: _OutOpt = None,
) -> None:
    """Generate criterion→evidence bindings from an audit profile.

    Each binding maps a control ID to capsule files (path + sha256) that
    evidence it; status mirrors ControlCoverage semantics.

    Scope: single capsule.

    \b
    Examples:
      nova evidence bind 01HX... --profile eu-ai-act-high-risk
      nova evidence bind 01HX... --profile gdpr --key ed25519.pem
    """
    capsule_dir = _resolve_capsule(capsule)
    if key is not None:
        # A signature vouches for the capsule; the unsigned report carries the finding.
        _require_covered(capsule_dir)
    try:
        bindings = build_bindings(capsule_dir, profile)
    except CapsuleEntryError as exc:
        # A link, FIFO, device or unreadable file where an evidence stream belongs
        # (CapsuleRequiredFileError is a subclass): never followed, never hashed.
        console.print(f"[red]Capsule file refused:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    except (ValueError, FileNotFoundError) as exc:
        console.print(f"[red]Unknown audit profile:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    codes = {f.code for b in bindings for f in b.findings}
    if "seal_invalid" in codes:
        console.print(
            f"[red]Finding:[/red] {escape(str(capsule_dir))} carries a .seal that failed seal "
            "verification (for example edited after sealing, or a damaged seal); it is "
            "not cited as evidence. Run `nova verify` on the capsule for the reasons."
        )
    if "seal_unbound" in codes:
        # not an error: the seal verifies and is cited, it just cannot show edits to the streams
        console.print(
            f"[yellow]Notice:[/yellow] {escape(str(capsule_dir))} has a .seal that verifies "
            "but does not name some or all of the capsule's evidence streams (seal_unbound), "
            "so an edit to them would not be detected by the seal. This does not say the "
            "capsule was edited; run `nova verify` on the capsule to see what the seal covers."
        )
    doc = {"bindings": [b.model_dump() for b in bindings]}
    if key is None:
        path = output or Path("criterion-bindings.json")
        if output is None:
            check_chosen_output(path)
        _write_output(path, json.dumps(doc, indent=2) + "\n", chosen=output is not None)
        console.print(
            f"Wrote {len(bindings)} binding(s) to {safe(path)} "
            f"({escape(sum(1 for b in bindings if b.binding_status == 'satisfied'))} satisfied)"
        )
        return
    signer = _load_signer(key)
    try:
        envelope = attest_bindings(capsule_dir, _run_id(capsule_dir), bindings, signer)
    except (CapsuleEntryError, FileNotFoundError) as exc:
        # capsule.yaml is the signed subject: a linked or vanished one signs nothing.
        console.print(f"[red]✗[/red] {safe(exc)} — nothing was signed.")
        raise typer.Exit(code=1) from exc
    path = output or Path("criterion-bindings.intoto.json")
    if output is None:
        check_chosen_output(path)
    _write_output(path, json.dumps(envelope, indent=2) + "\n", chosen=output is not None)
    console.print(f"[green]✓[/green] Signed criterion bindings: {safe(path)}")


@evidence_app.command("attest-replay")
def evidence_attest_replay_cmd(
    capsule: Annotated[str, typer.Argument(help="Run ID or capsule directory")],
    key: Annotated[
        Path,
        typer.Option(
            "--key",
            help="PEM-encoded ed25519 private key (attestations are always signed)",
        ),
    ],
    mode: Annotated[
        AttestReplayMode, typer.Option("--mode", help="Replay mode for re-performance")
    ] = AttestReplayMode.mocked,
    output: _OutOpt = None,
    output_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--output-dir",
            help="Base dir for replay output (default: $NOVAFABRIC_HOME/replays)",
        ),
    ] = None,
    certify: Annotated[
        bool,
        typer.Option(
            "--certify",
            help=(
                "Also emit a signed determinism certificate (ReplayAttestation, "
                "ADR-0094 B). It claims BIT_EXACT or BOUNDED_EQUIVALENT only "
                "for a measured comparison, which this command does not run, so "
                "it signs NON_DETERMINISTIC with the reasons"
            ),
        ),
    ] = False,
    anchor: Annotated[
        bool,
        typer.Option(
            "--anchor",
            help=(
                "Anchor the attestation digest into the capsule's accountability "
                "ledger (per-stream hash chain + signed checkpoint, ADR-0094 A)"
            ),
        ),
    ] = False,
    root_pubkey: Annotated[
        Optional[Path],
        typer.Option(
            "--root-pubkey",
            help=(
                "With --anchor: the operator-held root public key (PEM) the ledger's "
                "attestation lines are checked against. Needed once the signing key has "
                "been rotated, and --key must then be the current key. Without it the "
                "signing key is the root."
            ),
        ),
    ] = None,
) -> None:
    """Replay the run and emit a signed re-performance attestation.

    Signs the replay mode, a verdict and a digest of the replay result (status, exit code,
    mocked-call counts and, for a ``mocked`` replay, its fidelity comparison). The verdict is
    ``semantic-match`` or ``mismatch`` only when a ``mocked`` replay compared the replay with
    the recording, and ``not-compared`` otherwise (the forensic, exact and semantic checks
    execute nothing). Exit 2 on ``mismatch``. ``--certify`` and ``--anchor`` (ADR-0094,
    experimental) add output; they do not change the verdict or the exit code. On a
    sealed capsule the files ``--anchor`` writes are not covered by the seal; one
    warning on stderr says so.

    ``--mode exact`` re-executes nothing: it attests whether the recorded run
    meets the exact-replay preconditions, and refuses (exit 1, nothing signed)
    when the run is not exact-eligible.

    Scope: single capsule; runs the replay engine under its safety defaults.

    \b
    Examples:
      nova evidence attest-replay 01HX... --key ed25519.pem
      nova evidence attest-replay 01HX... --key ed25519.pem --mode exact
      nova evidence attest-replay 01HX... --key ed25519.pem --certify --anchor
    """
    from novafabric.replay._engine import ReplayEngine
    from novafabric.replay._flags import ReplayFlags

    capsule_dir = _resolve_capsule(capsule)
    _require_covered(capsule_dir)
    path = output or Path(f"reperformance-{capsule_dir.name}.intoto.json")
    if output is None:  # before the replay runs, so that a refusal leaves nothing
        check_chosen_output(path)
    signer = _load_signer(key)
    root_pem: bytes | None = None
    if root_pubkey is not None:
        try:
            root_pem = read_regular_bytes(root_pubkey)
        except OSError as exc:
            console.print(f"[red]Failed to read --root-pubkey:[/red] {safe(exc)}")
            raise typer.Exit(code=1) from exc
    if anchor:
        _require_anchorable(capsule_dir, signer, root_pem)
    base = output_dir or default_replays_dir()
    flags = ReplayFlags(mode=mode.value, output_dir=base)
    result = ReplayEngine(capsule_dir=capsule_dir, flags=flags, base_dir=base).run()
    try:
        replay_capsule: Path | None = base / result.replay_id
        if replay_capsule is not None and not (replay_capsule / "capsule.yaml").is_file():
            replay_capsule = None
        attestation = build_reperformance_attestation(
            capsule_dir, result, replay_capsule=replay_capsule
        )
    except (NotAttestableError, CapsuleManifestMissingError) as exc:
        console.print(f"[red]✗[/red] {safe(exc)} — nothing was signed.")
        raise typer.Exit(code=1) from exc
    try:
        envelope = sign_reperformance(
            attestation, signer, replay_capsule=replay_capsule, original_capsule=capsule_dir
        )
    except NotAttestableError as exc:
        console.print(f"[red]✗[/red] {safe(exc)} — nothing was signed.")
        raise typer.Exit(code=1) from exc
    _write_output(path, json.dumps(envelope, indent=2) + "\n", chosen=output is not None)
    console.print(
        f"[green]✓[/green] Re-performance attestation: {safe(path)} "
        f"(mode={safe(attestation.replay_mode)}, match={safe(attestation.match)})"
    )
    from novafabric.trust.ledger._anchor import NotCurrentKeyError  # noqa: PLC0415

    try:
        checkpoint = (
            _anchor_attestation(capsule_dir, path, signer, root_pem) if anchor else None
        )
    except NotCurrentKeyError as exc:  # rotated while the replay ran
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    except (OSError, ValueError, CapsuleEntryError) as exc:  # changed while it ran
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        console.print(
            "The attestation file is written; no line was appended to the capsule. Fix "
            f"what stopped the anchor ({safe(exc)}), then run the same command again.",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from exc
    if anchor and sealed_capsule_containing(capsule_dir) is not None:
        typer.echo(
            "warning: attestations.jsonl and .ledger/ are not covered by the seal; "
            "nova verify --strict will report them",
            err=True,
        )
    if certify:
        _certify_attestation(
            capsule_dir, attestation, signer, path, checkpoint, replay_capsule=replay_capsule
        )
    if attestation.match == "mismatch":
        raise typer.Exit(code=2)


def _anchor_attestation(
    capsule_dir: Path,
    attestation_path: Path,
    signer: LocalSigner,
    root_public_pem: bytes | None = None,
) -> "CheckpointRecord":
    """Seal the attestation digest via the ADR-0094 A local anchor path.

    Appends one digest record to ``<capsule>/attestations.jsonl`` (a new
    evidence stream — existing streams are never modified), then runs the
    shared ledger anchor path: per-stream sidecar chains + a DSSE-signed
    checkpoint with a local finalize anchor. Returns the checkpoint record.
    """
    import hashlib
    from datetime import datetime, timezone

    from novafabric.trust.ledger import anchor_capsule
    from novafabric.trust.ledger._anchor import (
        NotCurrentKeyError,
        append_attestation_line,
        manifest_run_id,
        require_not_rotated_away,
        require_writable_ledger,
        sign_attestation_line,
    )

    # Again: the capsule can have changed while the replay ran.
    require_writable_ledger(capsule_dir, appending=True)
    record = {
        "kind": "reperformance-attestation",
        "run_id": manifest_run_id(capsule_dir) or capsule_dir.resolve().name,
        "attestation_file": attestation_path.name,
        "attestation_sha256": hashlib.sha256(
            attestation_path.read_bytes()
        ).hexdigest(),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    def _line(data: bytes) -> dict[str, Any]:
        # The key may have been rotated away while the replay ran.
        require_not_rotated_away(data, signer.public_pem)
        return sign_attestation_line(record, signer)

    append_attestation_line(capsule_dir, _line, operation="nova evidence attest-replay")

    try:
        checkpoint = anchor_capsule(capsule_dir, signer, root_public_pem=root_public_pem)
    except NotCurrentKeyError:
        raise
    except (OSError, ValueError, CapsuleEntryError) as exc:
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        console.print(
            "The attestation line is recorded but not anchored. Fix what stopped the anchor "
            f"({safe(exc)}), then run `nova ledger anchor` on this capsule with the same "
            "--key; attest-replay would add a second line.",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]✓[/green] Anchored attestation digest into ledger "
        f"(checkpoint {safe(checkpoint.checkpoint_id)})"
    )
    return checkpoint


def _certify_attestation(
    capsule_dir: Path,
    attestation: ReperformanceAttestation,
    signer: LocalSigner,
    attestation_path: Path,
    checkpoint: "CheckpointRecord | None",
    replay_capsule: Path | None = None,
) -> None:
    """Emit the DSSE-signed determinism certificate (ADR-0094 B).

    Reuses the shipped determinism-cert module: pins are extracted from the
    capsule (missing pins are recorded as null, never fabricated), the class
    follows the normative downgrade rule, and ``ledger_ref`` back-links to
    the checkpoint from ``--anchor`` or a pre-existing one when present.

    No comparison is passed to the classifier: nothing here measures a digest pair
    or a metric against the original run, and ``--mode exact`` checks eligibility
    and re-executes nothing, so an ``exact`` verdict cannot become ``BIT_EXACT``.
    The certificate states ``NON_DETERMINISTIC`` and why; it never signs an
    equivalence it did not measure.
    """
    from novafabric.evidence.replay_attestation import (
        LedgerRef,
        attest_replay,
        classify_match_verdict,
        from_reperformance,
        pinned_block_from_capsule,
    )

    ledger_ref: Optional[LedgerRef] = None
    if checkpoint is not None:
        ledger_ref = LedgerRef(
            checkpoint_id=checkpoint.checkpoint_id,
            capsule_id=checkpoint.capsule_id,
            merkle_root=(checkpoint.merkle or {}).get("root"),
        )
    else:
        ledger_ref = _existing_ledger_ref(capsule_dir)

    pinned = pinned_block_from_capsule(capsule_dir)
    determinism_class, reasons = classify_match_verdict(attestation.match, pinned)
    certificate = from_reperformance(
        attestation,
        determinism_class=determinism_class,
        pinned=pinned,
        ledger_ref=ledger_ref,
        reasons=reasons or None,
    )
    cert_envelope = attest_replay(
        certificate, signer, replay_capsule=replay_capsule, original_capsule=capsule_dir
    )
    cert_path = (
        attestation_path.parent
        / f"replay-attestation-{capsule_dir.name}.intoto.json"
    )
    _write_output(cert_path, json.dumps(cert_envelope, indent=2) + "\n", chosen=False)
    if attestation.fidelity is None:
        compared = "no comparison was recorded"
    else:
        verdict = attestation.fidelity.get("verdict")
        compared = (
            f"the replay's fidelity comparison ({verdict}) is recorded but is not a measured "
            "digest comparison of two capsules"
        )
    console.print(
        f"[green]✓[/green] Determinism certificate: {safe(cert_path)} "
        f"(class={safe(determinism_class)}; {safe(compared)}, so no determinism "
        "guarantee is established; nothing re-executed by this certificate)"
    )


def _existing_ledger_ref(capsule_dir: Path) -> "LedgerRef | None":
    """LedgerRef for a pre-existing checkpoint, or None when not anchored."""
    from novafabric.evidence.replay_attestation import LedgerRef
    from novafabric.trust.ledger._anchor import anchor_outputs_outside_seal
    from novafabric.trust.ledger._checkpoint import checkpoint_path

    path = checkpoint_path(capsule_dir)
    checkpoint_name = path.relative_to(capsule_dir).as_posix()
    if not path.exists() or checkpoint_name in anchor_outputs_outside_seal(capsule_dir):
        # Written after sealing: nothing shows what is in it, so it is not cited.
        return None
    try:
        data = json.loads(
            read_capsule_file(capsule_dir, checkpoint_name, operation="evidence attest-replay")
        )
    except (OSError, ValueError, RecursionError, CapsuleEntryError):
        return None
    checkpoint_id = data.get("checkpoint_id") if isinstance(data, dict) else None
    if not checkpoint_id:
        return None
    merkle = data.get("merkle")
    try:
        return LedgerRef(
            checkpoint_id=str(checkpoint_id),
            capsule_id=data.get("capsule_id"),
            merkle_root=merkle.get("root") if isinstance(merkle, dict) else None,
        )
    except ValueError:  # a field that is not text: not a checkpoint to cite
        return None


@evidence_app.command("bind-custody")
def evidence_bind_custody_cmd(
    capsule: Annotated[str, typer.Argument(help="Run ID or capsule directory")],
    custodian_id: Annotated[
        Optional[str],
        typer.Option(
            "--custodian",
            help="Custodian identity (e.g. email). Omit to mark operator_declared (I3).",
        ),
    ] = None,
    custodian_role: Annotated[
        Optional[str], typer.Option("--role", help="Custodian role")
    ] = None,
    provenance: Annotated[
        str,
        typer.Option(
            "--provenance",
            help="novaseal-identity | oidc | operator_declared",
        ),
    ] = "operator_declared",
    timestamp_ok: Annotated[
        bool,
        typer.Option(
            "--timestamp-ok/--no-timestamp-ok",
            help=(
                "Assert an RFC 3161 timestamp verifies for this capsule against a TSA trust "
                "anchor (FRE-902(14) point 4): `nova verify --tsa-ca-bundle` reports "
                "timestamp_trust=anchored. An unanchored token is not trusted time."
            ),
        ),
    ] = False,
    key: _KeyOpt = None,
    output: _OutOpt = None,
) -> None:
    """Build the chain-of-custody + FRE-902(14) self-authentication block (ADR-0095).

    Technical material only; a court decides admissibility.

    Witnessed-or-declared (I3): fields NovaFabric cannot witness are emitted null
    with provenance=operator_declared, never fabricated. With ``--key`` the capsule
    hash is signed and the signature verified, so ``signature_verifies`` is real.

    Scope: single capsule.

    \b
    Examples:
      nova evidence bind-custody 01HX... --custodian alice@corp --provenance oidc --key ed25519.pem
      nova evidence bind-custody path/to/capsule -o custody.json
    """
    sources = get_args(Custodian.model_fields["provenance"].annotation)
    if provenance not in sources:
        typer.echo(f"error: --provenance must be one of: {', '.join(sources)}.", err=True)
        raise typer.Exit(code=2)
    if not custodian_id and (custodian_role or provenance != "operator_declared"):
        typer.echo(
            "Note: --role and --provenance describe the custodian; without --custodian "
            "they are not recorded.",
            err=True,
        )
    capsule_dir = _resolve_capsule(capsule)
    require_readable_capsule(capsule_dir, "nova evidence bind-custody", seal_checked=True)
    # Signed or not, the block asserts how the capsule was acquired.
    _require_covered(capsule_dir)
    custodian = None
    if custodian_id:
        custodian = Custodian(
            identity=custodian_id,
            role=custodian_role,
            provenance=provenance,  # type: ignore[arg-type]
        )
    signer = _load_signer(key) if key else None
    block = admissibility_block(
        capsule_dir,
        audit_log_path=resolve_audit_log_path(),
        custodian=custodian,
        signer=signer,
        timestamp_ok=timestamp_ok,
    )
    unattributed = block["chain_of_custody"].get("unattributed_events")
    if unattributed:
        typer.echo(
            f"Note: {len(unattributed)} audit entry(ies) under the folder name "
            f"{printable(capsule_dir.name)} name no run; the block lists them under "
            "unattributed_events, not as custody events.",
            err=True,
        )
    payload = json.dumps(block, indent=2)
    if output:
        _write_output(output, payload + "\n")
        console.print(
            f"[green]✓[/green] custody block "
            f"({safe(block['admissibility_status'])}) → {safe(output)}"
        )
    else:
        typer.echo(payload)


@evidence_app.command("check-admissibility")
def evidence_check_admissibility_cmd(
    block_file: Annotated[
        Path,
        typer.Argument(help="Admissibility/custody JSON (from bind-custody)"),
    ],
    capsule: Annotated[
        Optional[str],
        typer.Option(
            "--capsule",
            help="Run ID or capsule directory the block describes (recomputes its hash "
            "and looks its custody events up in the audit log)",
        ),
    ] = None,
    pubkey: Annotated[
        Optional[Path],
        typer.Option(
            "--pubkey",
            help="PEM ed25519 public key you trust to have signed the block (the key "
            "the block itself names is never trusted)",
            exists=True,
            dir_okay=False,
        ),
    ] = None,
    timestamp_ok: Annotated[
        bool,
        typer.Option(
            "--timestamp-ok/--no-timestamp-ok",
            help=(
                "The checker has independently verified an RFC 3161 timestamp against a TSA "
                "trust anchor (timestamp_trust=anchored, not merely an intact token)."
            ),
        ),
    ] = False,
) -> None:
    """Re-witness the five-point FRE-902(14) gate for a custody block (ADR-0095).

    Nothing is read from the block's own verdicts (review cli-a-01): the signature
    is re-verified under ``--pubkey``, the capsule's Merkle root is recomputed from
    ``--capsule``, and the custody events must be exactly those the local
    hash-chained audit log holds for that run. A point the checker was not given
    the material for fails, so a block alone is never self-authenticating. Exits 3
    unless the result is ``self-authenticating``.

    Scope: one custody block.

    \b
    Examples:
      nova evidence check-admissibility custody.json --capsule 01HX... \\
          --pubkey signer.pub.pem --timestamp-ok
    """
    try:
        data = json.loads(block_file.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        console.print(f"[red]Cannot read custody block:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    if not isinstance(data, dict):
        console.print("[red]Cannot read custody block:[/red] not a JSON object")
        raise typer.Exit(code=1)

    capsule_dir = _resolve_capsule(capsule) if capsule is not None else None
    try:
        trusted_pem = read_regular_bytes(pubkey) if pubkey is not None else None
    except OSError as exc:
        console.print(f"[red]Failed to read --pubkey:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    result = reverify_admissibility(
        data,
        capsule_dir=capsule_dir,
        trusted_public_pem=trusted_pem,
        audit_log_path=resolve_audit_log_path(),
        timestamp_ok=timestamp_ok,
    )
    for point, ok in result.points.items():
        mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
        console.print(f"  {mark} {safe(point)}")
    for reason in result.reasons:
        console.print(f"    - {escape(reason)}")
    for note in result.notes:
        console.print(f"  Note: {escape(note)}", soft_wrap=True)
    console.print(f"admissibility_status: [bold]{safe(result.status)}[/bold]")
    if result.status != "self-authenticating":
        raise typer.Exit(code=3)


@evidence_app.command("export-selection")
def evidence_export_selection_cmd(
    capsule: Annotated[
        list[Path],
        typer.Argument(
            exists=True, file_okay=False, help="Run Capsule directories to hand over"
        ),
    ],
    population: Annotated[
        Path,
        typer.Option(
            "--population",
            exists=True,
            dir_okay=False,
            help="Text file of every run ID in scope, one per line",
        ),
    ],
    key: Annotated[
        Path,
        typer.Option(
            "--key", exists=True, dir_okay=False, help="PEM-encoded ed25519 private key"
        ),
    ],
    output: Annotated[
        Path, typer.Option("--output", "-o", help="Evidence Bundle ZIP to write")
    ],
    require_seal: Annotated[
        bool,
        typer.Option("--require-seal", help="Refuse (exit 2) a capsule that carries no .seal"),
    ] = False,
    allow_unsafe_skips: Annotated[
        bool,
        typer.Option(
            "--allow-unsafe-skips",
            help="Permit export when redaction-proof.json contains unsafe_skips entries",
        ),
    ] = False,
    exported_by: Annotated[
        Optional[str],
        typer.Option(
            "--exported-by", help="Who exports, in your words. Signed, sent and not checked"
        ),
    ] = None,
    authority: Annotated[
        Optional[str],
        typer.Option(
            "--authority",
            help="What allows the export, such as a request number. Signed, sent and not checked",
        ),
    ] = None,
) -> None:
    """Export some of the runs in scope as one bundle that says what it leaves out (experimental).

    The bundle carries selection.json, covered by its signature: every run ID in
    --population, split into the runs it holds and the runs it leaves out, with the counts.
    `nova verify` then reports a PARTIAL hand-over, offline. The recipient sees the IDs of
    the runs left out. Every capsule must be in the list.

    --exported-by and --authority are signed as "stated by the exporter, not checked". This
    command checks no permission; only the export policy, when you run one, can refuse.

    Scope: the named capsules; writes one ZIP.

    \b
    Examples:
      nova evidence export-selection runs/<run-id> runs/<run-id> --population runs.txt \\
        --key signing_key.pem --output handover.zip
    """
    from novafabric.cli.export_evidence import _staging_folder  # noqa: PLC0415
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        CapsuleSealInvalidError,
    )
    from novafabric.evidence.bundle import (  # noqa: PLC0415
        CapsuleSetBundleBuilder,
        CapsuleValidationError,
        PolicyAuditUnavailableError,
        UnsafeSkipsError,
        UnusableProofError,
    )
    from novafabric.policy import PolicyDeniedError  # noqa: PLC0415

    if output.exists() and any(output.samefile(p) for p in (population, key)):
        console.print("[red]Error:[/red] --output is one of the input files")
        raise typer.Exit(code=1)
    signer = _load_signer(key)
    try:
        lines = population.read_text(encoding="utf-8").splitlines()
        with _staging_folder() as work:
            builder = CapsuleSetBundleBuilder(
                capsule,
                signer,
                output,
                allow_unsafe_skips=allow_unsafe_skips,
                require_seal=require_seal,
                workspace=work,
                population=[line.strip() for line in lines if line.strip()],
                exported_by=exported_by,
                authority=authority,
            )
            builder.build()
    except CapsuleSealInvalidError as exc:
        # As `nova export-evidence` does: exit 2, no file written.
        raise typer.BadParameter(str(exc)) from exc
    except (UnsafeSkipsError, UnusableProofError) as exc:
        console.print(f"[red]Error:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=2) from exc
    except (
        CapsuleEntryError,
        CapsuleValidationError,
        PolicyAuditUnavailableError,
        PolicyDeniedError,
        SelectionError,
        OSError,
        UnicodeDecodeError,
    ) as exc:
        console.print(f"[red]Error:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    assert builder.selection is not None  # build() sets it whenever a population is given
    console.print(f"evidence bundle written: {safe(output)}", soft_wrap=True)
    console.print(safe(builder.selection.note()), soft_wrap=True)
    if builder.selection.partial:
        console.print("The recipient sees the IDs of the runs left out.", soft_wrap=True)
    for note in builder.seal_notes:
        console.print(f"[yellow]![/yellow] {safe(note)}", soft_wrap=True)


@evidence_app.command("sample-index")
def evidence_sample_index_cmd(
    population: Annotated[
        Path,
        typer.Option(
            "--population",
            exists=True,
            dir_okay=False,
            help="Text file of every run ID in scope, one per line",
        ),
    ],
    key: Annotated[
        Path,
        typer.Option(
            "--key", exists=True, dir_okay=False, help="PEM-encoded ed25519 private key"
        ),
    ],
    output: Annotated[
        Path, typer.Option("--output", "-o", help="Signed index (DSSE JSON) to write")
    ],
    bundles: Annotated[
        Optional[list[Path]],
        typer.Option(
            "--bundle",
            exists=True,
            dir_okay=False,
            help="Evidence Bundle ZIP of a sampled run (repeatable)",
        ),
    ] = None,
    size: Annotated[
        Optional[int], typer.Option("--size", help="Number of runs to sample (with --seed)")
    ] = None,
    seed: Annotated[
        Optional[str], typer.Option("--seed", help="Seed of the deterministic sample")
    ] = None,
    select: Annotated[
        Optional[list[str]],
        typer.Option("--select", help="Choose this run ID by hand (repeatable)"),
    ] = None,
    control: Annotated[
        Optional[list[str]],
        typer.Option("--control", help="AIUC-1 control ID the sample is for (repeatable)"),
    ] = None,
    control_release: Annotated[
        Optional[str],
        typer.Option("--control-release", help="AIUC-1 release the control IDs refer to"),
    ] = None,
) -> None:
    """Sign which runs were sampled for review, and their Evidence Bundles (experimental).

    Writes a DSSE envelope holding every listed run ID, the sample, and each sampled
    bundle's SHA-256. A sampled run with no bundle is
    listed without one. Every bundle must verify and hold a sampled run; when an evidence
    trust list is configured, its signer must be in it, and ``signer_trust`` records the
    result. For each run with
    a bundle the index repeats when it started and finished, how it was captured and at
    which capture level, as its signed capsule records them. It is supporting
    evidence only: no AIUC accreditation or endorsement.

    Scope: the files named here; writes one JSON file.

    \b
    Examples:
      nova evidence sample-index --population runs.txt --size 5 --seed s1 \\
        --bundle run-a.zip --key signing_key.pem --output sample-index.json
    """
    inputs = (population, key, *(bundles or []))
    if output.exists() and any(output.samefile(p) for p in inputs):
        console.print("[red]Error:[/red] --output is one of the input files")
        raise typer.Exit(code=1)
    signer = _load_signer(key)
    try:
        lines = population.read_text(encoding="utf-8").splitlines()
        envelope = build_sample_index(
            [line.strip() for line in lines if line.strip()],
            bundles or [],
            signer,
            now=datetime.now(timezone.utc),
            size=size,
            seed=seed,
            selected=select or [],
            controls=control or [],
            control_release=control_release,
        )
        _write_output(output, json.dumps(envelope, indent=2) + "\n")
    except (OSError, ValueError) as exc:  # SampleIndexError is a ValueError
        console.print(f"[red]Error:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    predicate = decode_predicate(envelope)
    counts = predicate["counts"]
    if any(s.get("signer_trust") == "unanchored" for s in predicate["samples"]):
        typer.echo(
            "Warning: no evidence trust list, so nothing checked who signed the bundles: "
            "the index says unanchored.",
            err=True,
        )
    console.print(
        f"Wrote signed sample index: {int(counts['selected'])} of "
        f"{int(counts['population'])} runs, {int(counts['without_bundle'])} without a "
        f"bundle (signer {safe(signer.keyid)})",
        soft_wrap=True,
    )


@evidence_app.command("verify-sample")
def evidence_verify_sample_cmd(
    index: Annotated[Path, typer.Argument(help="Signed sample index (DSSE JSON)")],
    bundle_dir: Annotated[
        Path,
        typer.Option(
            "--bundle-dir", exists=True, file_okay=False, help="Directory holding the bundles"
        ),
    ],
    public_key: Annotated[
        Path,
        typer.Option(
            "--public-key",
            exists=True,
            dir_okay=False,
            help="Signer's public key, obtained separately from the index",
        ),
    ],
    bundle_key: Annotated[
        Optional[list[Path]],
        typer.Option(
            "--bundle-key",
            exists=True,
            dir_okay=False,
            help="Public key that signs the bundles, if not --public-key (repeatable)",
        ),
    ] = None,
) -> None:
    """Check a sample index and its bundles offline, under pinned keys (experimental).

    Prints one status per sampled run: VALID, INVALID_SEAL, UNSIGNED, MISSING,
    INCOMPLETE, UNVERIFIABLE or NOT_OBSERVED. Exit 0 only when every one is VALID.
    VALID is about the seal: it does not show that a control is met, that the capture is
    complete, or that the sample is representative.

    Scope: reads the named files only; needs no server, database or network.

    \b
    Examples:
      nova evidence verify-sample sample-index.json --bundle-dir bundles/ \\
        --public-key signer.pub.pem
    """
    try:
        report = verify_sample_index(
            json.loads(index.read_text(encoding="utf-8")),
            bundle_dir,
            public_pem=read_regular_bytes(public_key),
            bundle_pems=[read_regular_bytes(p) for p in bundle_key or []],
        )
    except (OSError, ValueError, RecursionError) as exc:  # SampleIndexError included
        console.print(f"[red]✗[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    # ascii() so that a run ID from the index cannot drive the terminal.
    for result in report.results:
        typer.echo(f"{result.status.value:<13} {result.run_id!a}  {result.reason}")
        if result.recorded is not None:
            typer.echo(" " * 14 + "; ".join(f"{k}: {v}" for k, v in result.recorded.items()))
    for problem in report.problems:
        typer.echo(f"INDEX PROBLEM {problem!a}")
    # Signed, but not necessarily well formed: a wrong shape is among the problems above.
    counts = report.index["counts"]
    counts = counts if isinstance(counts, dict) else {}
    typer.echo(
        f"sampled {counts.get('selected')!a} of {counts.get('population')!a} listed runs; "
        f"omitted {counts.get('omitted')!a}"
    )
    if not report.ok:
        typer.echo("NOT PASSED: not every sampled run is VALID")
        raise typer.Exit(code=1)
    typer.echo("All sampled seals are VALID. This is not a finding about any control.")
