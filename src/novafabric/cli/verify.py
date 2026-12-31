"""nova verify — verify a capsule's NovaSeal signature, timestamp, and Merkle log."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console

from novafabric import _paths as _nf_paths
from novafabric._bounded_read import read_regular_bytes
from novafabric._oneline import PATH_LIMIT, one_line, visible
from novafabric.cli._capsule_ref import (
    CapsuleRefError,
    UnfinishedCapsuleRefError,
    capsule_path_field,
    resolve_capsule_ref,
)
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_local_path

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)


def verify_cmd(
    ctx: typer.Context,
    capsule_dir: Annotated[
        str,  # as typed: Path drops the "./" and "/" that make it a path, not a run id
        typer.Argument(
            help=(
                "Path to the capsule directory to verify, its run id, or the path "
                "of an Evidence Bundle ZIP or an export-manifest.json (batch export, ADR-0141)"
            )
        ),
    ],
    seal_config: Annotated[
        str | None,
        typer.Option(
            "--seal-config",
            envvar="NOVAFABRIC_SEAL_CONFIG",
            help=(
                "Path to novaseal.yaml config (default: $NOVAFABRIC_HOME/novaseal.yaml, "
                "i.e. ~/.novafabric/novaseal.yaml only when NOVAFABRIC_HOME is unset)"
            ),
        ),
    ] = None,
    check_redaction: Annotated[
        Optional[Path],
        typer.Option(
            "--check-redaction",
            help=(
                "Path to a redaction_proof_report.seal.json file. Verifies the "
                "NovaSeal DSSE envelope of a nova subject-proof report instead of a "
                "capsule: the positional argument is then the report JSON the seal "
                "must cover. --ca-bundle validates the signer chain."
            ),
            exists=False,
            dir_okay=False,
        ),
    ] = None,
    backend: Annotated[
        str,
        typer.Option(
            "--backend",
            help=(
                "Verification backend: 'local' (ECDSA P-256 DSSE, default) or "
                "'sigstore' (Sigstore bundle verification). "
                r'Requires pip install "novafabric\[sigstore]" for the sigstore backend.'
            ),
        ),
    ] = "local",
    capsule_id: Annotated[
        str,
        typer.Option(
            "--capsule-id",
            help=(
                "Capsule ID for Sigstore bundle lookup "
                "(required when --backend sigstore is used without a .seal/ dir)."
            ),
        ),
    ] = "",
    home: Annotated[
        str,
        typer.Option(
            "--home",
            help="NovaFabric home dir for Sigstore bundle lookup (default: ~/.novafabric).",
        ),
    ] = "",
    public_key: Annotated[
        Optional[Path],
        typer.Option(
            "--public-key",
            help=(
                "PEM-encoded ed25519 public key of the export signer "
                "(required when verifying an export-manifest.json; for an Evidence "
                "Bundle ZIP, the key every attestation must be signed with)."
            ),
        ),
    ] = None,
    pq_public_key: Annotated[
        Optional[Path],
        typer.Option(
            "--pq-public-key",
            help=(
                "Experimental. PEM ML-DSA-65 public key: an Evidence Bundle ZIP must "
                "have a <bundle>.mldsa.json signed by it, or verification fails."
            ),
        ),
    ] = None,
    dest: Annotated[
        Optional[str],
        typer.Option(
            "--dest",
            help=(
                "Read exported member blobs from this directory or s3:// URI "
                "(export-manifest verification only; default: the folder the manifest "
                "is in. The destination the manifest records is never read on its own)."
            ),
        ),
    ] = None,
    ca_bundle: Annotated[
        Optional[Path],
        typer.Option(
            "--ca-bundle",
            help=(
                "Operator CA bundle (concatenated PEM) to validate the DSSE signer "
                "certificate chain against, offline (ADR-0055, experimental; local "
                "backend only). Overrides ca_bundle in novaseal.yaml. A chain that "
                "does not reach a bundle anchor fails verification."
            ),
            dir_okay=False,
        ),
    ] = None,
    crl_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--crl-dir",
            help=(
                "Directory of operator-synced CRLs (DER or PEM) to revocation-check the "
                "validated signer chain against, offline — never fetched (ADR-0070 §3, "
                "experimental). Requires --ca-bundle (or ca_bundle in novaseal.yaml); "
                "overrides crl_dir in novaseal.yaml. A revoked certificate always fails; "
                "a missing/stale/invalid CRL is a visible warning unless --crl-strict."
            ),
            file_okay=False,
        ),
    ] = None,
    crl_strict: Annotated[
        bool,
        typer.Option(
            "--crl-strict",
            help=(
                "With --crl-dir: also fail when a chain certificate has no CRL, only a "
                "stale CRL, or only CRLs whose signature does not verify "
                "(ADR-0070 crl_strict). Also enabled by crl_strict: true in novaseal.yaml."
            ),
        ),
    ] = False,
    tsa_ca_bundle: Annotated[
        Optional[Path],
        typer.Option(
            "--tsa-ca-bundle",
            help=(
                "Operator TSA CA bundle (concatenated PEM). When the capsule or Evidence "
                "Bundle carries an RFC 3161 token (manifest.dsse.tsr), also verify its "
                "CMS signature, the TSA certificate's critical id-kp-timeStamping EKU, "
                "the message imprint, and the chain to this bundle at the token's "
                "genTime, offline (ADR-0070 §1, experimental). With TSA anchors set, a "
                "missing or empty token FAILS (it is not covered by the DSSE signature). "
                "Overrides tsa_ca_certs in novaseal.yaml; --crl-dir/--crl-strict also "
                "apply to this chain (revocation as of genTime, CRL freshness judged now)."
            ),
            dir_okay=False,
        ),
    ] = None,
    json_out: Annotated[
        bool,
        typer.Option(
            "--json",
            help=(
                "Print one JSON object instead of the text report (capsule directories "
                "and Evidence Bundle ZIPs, local backend). Carries identity_trust and "
                "timestamp_ok (null when the capsule has no RFC 3161 token) — ADR-0301, "
                "timestamp_trust "
                "(anchored|unanchored|absent|invalid), sealer_log and unanchored_claims. "
                "Exit code is unchanged."
            ),
        ),
    ] = False,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help=(
                "Also exit 1 when a passing check rests on something no anchor you "
                "trust vouches for (capsule directories, local backend): a "
                "self-asserted signer (no --ca-bundle), a timestamp whose TSA is not "
                "anchored (no --tsa-ca-bundle / tsa_ca_certs), Merkle inclusion shown "
                "only by the proof the capsule carries or not checked, or "
                "sealer_log=unverifiable-other-version; and exit 1 when the capsule "
                "holds a file the seal does not cover. Listed as unanchored_claims. "
                "On an export-manifest.json: exit 1 when a member holds anything "
                "its seal does not cover, or carries capture_incomplete or "
                "capture_tampered, or when a blob is a symbolic link."
            ),
        ),
    ] = False,
    ledger_pubkey: Annotated[
        Optional[Path],
        typer.Option(
            "--ledger-pubkey",
            help=(
                "With --strict: PEM ed25519 public key of the accountability-ledger signer. "
                "Lists .ledger/ as a verified post-seal attachment, not as uncovered, when "
                "its checkpoint names this capsule's seal, the signature verifies with this "
                "key and every file under .ledger/ is one the checkpoint names, unchanged."
            ),
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Verify a capsule's cryptographic seal, timestamp, and Merkle log inclusion.

    Checks three layers of integrity in the .seal/ directory (local backend):
      • ECDSA P-256 DSSE signature
      • RFC 3161 timestamp (structural hash)
      • Merkle log inclusion (proof carried in the capsule, and/or the local log)

    With ``--backend sigstore``, verifies the Sigstore bundle stored under
    ``<home>/sigstore/<capsule_id>.bundle.json``. If no Sigstore trust root can be
    fetched or read from the cache, it prints NOT CHECKED and exits 3. A failed
    capsule seal, or capture_incomplete or capture_tampered, exits 1 even when the
    Sigstore signature holds.

    Also reports the signer's trust level (ADR-0301): SELF-ASSERTED (the holder of
    the key signed; no anchor you trust vouches for it), LOCAL CA PINNED (chains to a
    `nova seal init` local CA you passed with --ca-bundle) or CA-ANCHORED (chains to
    another CA bundle you passed). A capsule without an RFC 3161 token reports the
    timestamp as NOT PRESENT (timestamp_ok=None), which does not fail verification.

    The timestamp line separates integrity from trust: OK means the token is intact,
    bound to this envelope and its TSA chain reached an anchor you passed
    (--tsa-ca-bundle or tsa_ca_certs) — timestamp_trust=anchored. Without an anchor a
    present token prints UNANCHORED (timestamp_trust=unanchored): anyone can mint a
    TSA certificate and sign any time, so the genTime it shows is a claim, not trusted
    time. It does not fail verification unless --strict.

    Completeness is never checked (--json: completeness=not_checked): a valid seal
    does not show that every event of the run was recorded.

    Exits 0 if all checks pass, 1 otherwise. Needs only the capsule: no NovaSeal
    config and no Merkle log are required (an independent auditor can verify on a
    fresh machine). With novaseal.yaml (or NOVAFABRIC_SEAL_CONFIG) the entry is also
    checked against the sealer's own Merkle log. A capsule that carries no
    inclusion proof (sealed by <= v0.102.x) and is not in a local log prints
    "Merkle log inclusion: NOT CHECKED" and does not fail. An entry missing from
    the sealer's log (a local log holding this signer's seals) fails. A v1 capsule
    on a host whose log is a newer v2 log (ADR-0313 migration) is UNVERIFIED unless
    the retired v1 log is listed in previous_merkle_dbs
    (sealer_log=unverifiable-other-version; --strict fails on it).

    Files the seal does not cover (added after sealing, including anything under
    .seal/ that is not part of the seal) are listed and do not change the exit
    code, unless --strict.

    --strict exits 1 unless every passing claim is anchored (see unanchored_claims
    in --json): signer CA-validated, timestamp absent or anchored, entry found in
    the sealer's log. It also exits 1 on files-not-covered: a file the seal does
    not cover, or a seal that names no files (made before evidence_digests). On an
    export-manifest.json it also exits 1 when a member carries capture_incomplete
    or capture_tampered.

    \b
    .ledger/ (nova ledger anchor) is written after sealing, so --strict fails on it.
    With --ledger-pubkey it is listed as a verified post-seal attachment instead,
    when the checks in that option's help all pass; otherwise the report is the one
    given without the option.

    A capsule whose capture stopped part way (nova capture killed, or a write that
    failed with the disk full) prints "incomplete capsule" and exits 1: it has no
    capsule.yaml, or a manifest that still carries metadata.capture_incomplete,
    sealed or not. An Evidence Bundle holding such a capsule fails the same way.

    Scope: single capsule.

    \b
    Examples:
      # Verify a capsule (local ECDSA backend)
      nova verify path/to/my-capsule/

      # Machine-readable result, incl. identity_trust
      nova verify --json path/to/my-capsule/

      # Pin the local seal CA written by `nova seal init`
      nova verify --ca-bundle ~/.novafabric/keys/novaseal/ca.crt.pem path/to/my-capsule/

      # Use an explicit seal config path
      nova verify --seal-config ~/configs/novaseal.yaml path/to/my-capsule/

      # Also validate the signer certificate chain against an operator CA bundle
      nova verify --ca-bundle /etc/novaseal/ca-bundle.crt path/to/my-capsule/

      # ... and revocation-check that chain against locally synced CRLs (offline)
      nova verify --ca-bundle /etc/novaseal/ca-bundle.crt \\
          --crl-dir /var/lib/novaseal/crl --crl-strict path/to/my-capsule/

      # Verify the RFC 3161 token's TSA chain against an operator TSA CA (offline)
      nova verify --tsa-ca-bundle /etc/novaseal/tsa-ca.pem path/to/my-capsule/

      # Fail unless signer, timestamp and log inclusion are all anchored
      nova verify --strict --ca-bundle ca.pem --tsa-ca-bundle tsa-ca.pem path/to/my-capsule/

      # ... and accept the ledger anchored on the sealed capsule, checked with its signer's key
      nova verify --strict --ca-bundle ca.pem --ledger-pubkey ledger.pub.pem path/to/my-capsule/

      # Verify a subject-proof report seal: the seal must cover exactly this report
      nova verify --check-redaction proof.seal.json proof.json

      # Verify a Sigstore bundle
      nova verify --backend sigstore --capsule-id <capsule-id> path/to/my-capsule/

      # Verify an Evidence Bundle ZIP (manifest_hash, digests, signatures, subjects)
      nova verify path/to/evidence-bundle.zip

      # ... and pin the key every attestation must be signed with
      nova verify --public-key signer.pub.pem path/to/evidence-bundle.zip
    """
    require_local_path(home, "--home")
    target = Path(capsule_dir)
    export_manifest = target.is_file() and _is_export_manifest(target)
    # NOVAFABRIC_SEAL_CONFIG configures the host; only the flag asks something of a bundle.
    # Compared by name: typer vendors its own click, whose ParameterSource is not click's.
    seal_config_source = ctx.get_parameter_source("seal_config")
    seal_config_flag = getattr(seal_config_source, "name", None) == "COMMANDLINE"
    # --json also reports an Evidence Bundle; options that only a capsule directory
    # takes still refuse it there.
    json_on_bundle = (
        target.suffix == ".zip"
        and check_redaction is None
        and backend == "local"
        and ca_bundle is None
        and not seal_config_flag
    )
    for flag, given in (("--json", json_out), ("--strict", strict)):
        # --strict also reads an export manifest: it fails on what a member's seal omits.
        if (
            given
            and not (flag == "--strict" and export_manifest)
            and not (flag == "--json" and json_on_bundle)
            and (
                check_redaction is not None
                or backend != "local"
                or target.suffix == ".zip"
                or target.is_file()
            )
        ):
            err_console.print(
                f"[red]Error:[/red] {safe(flag)} is supported for capsule directories with the "
                "local backend only."
            )
            raise typer.Exit(code=2)
    # Each path below reads only some options. Refuse the rest before anything
    # runs, so a dropped option can never sit behind a PASSED.
    options_given = {
        "--ca-bundle": ca_bundle is not None,
        "--tsa-ca-bundle": tsa_ca_bundle is not None,
        "--crl-dir": crl_dir is not None,
        "--crl-strict": crl_strict,
        "--seal-config": seal_config_flag,
        "--public-key": public_key is not None,
        "--pq-public-key": pq_public_key is not None,
        "--ledger-pubkey": ledger_pubkey is not None,
        "--dest": dest is not None,
        "--capsule-id": bool(capsule_id),
        "--home": bool(home),
    }

    # Handle --check-redaction standalone check. Before --ledger-pubkey is read, so
    # that option is refused as one this check does not read.
    if check_redaction is not None:
        _refuse_unhonoured_flags("redaction", backend=backend, given=options_given)
        _verify_redaction_seal(
            check_redaction, target,
            ca_bundle=ca_bundle, crl_dir=crl_dir, crl_strict=crl_strict,
        )
        return

    ledger_pem = None
    if ledger_pubkey is not None:
        ledger_pem = _read_ledger_pubkey(
            ledger_pubkey,
            strict=strict,
            capsule_directory=(
                backend == "local"
                and target.suffix != ".zip"
                and not target.is_file()
            ),
        )

    _refuse_unhonoured_flags(
        _verify_path(target, backend), backend=backend, given=options_given
    )

    # Evidence Bundle ZIP: the bundle manifest carries a sha256 for every
    # artifact, which is what makes the bundle tamper-evident — but nothing
    # recomputed them, so the guarantee shipped as written instructions in the
    # bundle README and every check had to be done by hand.
    if target.suffix == ".zip":
        if not target.is_file():
            if json_out:
                _emit_json(_bundle_refusal(f"bundle not found: {target.name}"))
            else:
                console.print(f"[red]Error:[/red] bundle not found: {safe(target)}")
            raise typer.Exit(code=1)
        _verify_evidence_bundle(
            target,
            tsa_ca_bundle=tsa_ca_bundle,
            crl_dir=crl_dir,
            crl_strict=crl_strict,
            public_key=public_key,
            pq_public_key=pq_public_key,
            json_out=json_out,
        )
        return

    # Batch export manifest (ADR-0141): a JSON file, not a capsule directory.
    if target.is_file() and _is_export_manifest(target):
        _verify_export_manifest_cli(target, public_key=public_key, dest=dest, strict=strict)
        return

    # Handle Sigstore backend path
    if backend == "sigstore":
        _verify_sigstore(target, capsule_id=capsule_id, home=home)
        return

    if backend not in ("local", "sigstore"):
        err_console.print(
            f"[red]Error:[/red] Unknown backend {safe(repr(backend))}. "
            "Choose 'local' or 'sigstore'."
        )
        raise typer.Exit(code=1)

    if not target.exists():
        # The run id `nova capture` prints, as `nova validate` and `nova replay` take it.
        # lexists: a dangling link here is what the user named, never a run id to look up.
        found: Path | None = None
        detail = ""
        if not os.path.lexists(target):
            try:
                found = resolve_capsule_ref(capsule_dir)
            except UnfinishedCapsuleRefError as exc:
                found = exc.path  # reported below, as the same run named by its path is
            except CapsuleRefError as exc:
                detail = str(exc)
        if found is None:
            if json_out:
                _emit_json({"valid": False, "sealed": None, "error": "capsule directory not found"})
            else:
                console.print(
                    f"[red]Error:[/red] capsule directory not found: {safe(capsule_dir)}",
                    soft_wrap=True,
                )
                if detail:
                    console.print(safe(detail), soft_wrap=True)
            raise typer.Exit(code=1)
        # Say which copy is checked: an auditor whose archive did not unpack here must
        # not read a pass on the store's copy as a pass on the archive.
        err_console.print(
            f"note: no {safe(target)} directory here; verifying {safe(found)}",
            soft_wrap=True,
        )
        target = found

    seal_dir = target / ".seal"
    # lexists: a dangling `.seal` link is verified (and fails), never "not sealed".
    if not os.path.lexists(seal_dir):
        incomplete = _capture_incomplete_message(target)
        if incomplete is not None:
            # Not "seal it next time": the capture stopped before its last write.
            if json_out:
                _emit_json(
                    {
                        **_which_capsule(target),
                        **_no_seal_digest(target),
                        "valid": False,
                        "sealed": False,
                        "identity_trust": "none",
                        "capture_incomplete": True,
                        "error": incomplete,
                        "not_covered_by_seal": None,
                        "completeness": "not_checked",
                    }
                )
                raise typer.Exit(code=1)
            console.print(f"[red]✗[/red] {safe(incomplete)}", soft_wrap=True)
            raise typer.Exit(code=1)
        _report_removed_seal(target, json_out=json_out)
        _report_unsealed(target, json_out=json_out)
        from novafabric.trust.novaseal.removed_seal import (  # noqa: PLC0415
            removed_seal_not_checked,
        )

        not_checked = removed_seal_not_checked(target)
        if json_out:
            _emit_json(
                {
                    **_which_capsule(target),
                    **_no_seal_digest(target),
                    "valid": False,
                    "sealed": False,
                    "identity_trust": "none",
                    "error": "capsule is not sealed (no .seal/ directory)",
                    "not_covered_by_seal": None,
                    "completeness": "not_checked",
                    **({"removed_seal_not_checked": not_checked} if not_checked else {}),
                }
            )
            raise typer.Exit(code=1)
        if not_checked:
            console.print(
                f"[yellow]No .seal/ directory found in {escape(str(target))}[/yellow]\n"
                f"Not checked: {safe(not_checked)}.",
                soft_wrap=True,
            )
            raise typer.Exit(code=1)
        console.print(
            f"[yellow]No .seal/ directory found in {safe(target)}[/yellow]\n"
            "This capsule was not sealed with NovaSeal. Sealing is opt-in: run "
            "`nova seal init` once to create a local sealing identity (or configure "
            "novaseal.yaml), then capture again."
        )
        raise typer.Exit(code=1)

    previous_quiet = console.quiet
    if json_out:
        console.quiet = True  # the text report is replaced by one JSON object
    try:
        with _seal_config_env(seal_config):
            _verify_capsule_dir(
                target,
                seal_dir,
                seal_config=seal_config,
                ca_bundle=ca_bundle,
                crl_dir=crl_dir,
                crl_strict=crl_strict,
                tsa_ca_bundle=tsa_ca_bundle,
                json_out=json_out,
                strict=strict,
                ledger_pem=ledger_pem,
            )
    finally:
        console.quiet = previous_quiet


# The options each verify path reads. A given option outside its path's set is
# refused (exit 2) instead of dropped: a dropped check followed by PASSED reads as the
# requested check having passed.
_HONOURS: dict[str, frozenset[str]] = {
    "bundle": frozenset({"--public-key", "--pq-public-key", "--tsa-ca-bundle"}),
    "manifest": frozenset({"--public-key", "--dest"}),
    "sigstore": frozenset({"--capsule-id", "--home", "--backend"}),
    "redaction": frozenset({"--ca-bundle"}),
    "capsule": frozenset(
        {
            "--ca-bundle",
            "--tsa-ca-bundle",
            "--crl-dir",
            "--crl-strict",
            "--seal-config",
            "--ledger-pubkey",
        }
    ),
}
# CRLs check one chain, so on these paths they count only with that chain's anchors.
_CRL_ANCHOR: dict[str, str] = {"bundle": "--tsa-ca-bundle", "redaction": "--ca-bundle"}
_PATH_NOTE: dict[str, tuple[str, str]] = {
    "redaction": (
        "--check-redaction",
        "it reads one report seal and checks its signature, the report it covers and, "
        "with --ca-bundle, the signer chain. CRLs apply only to that chain.",
    ),
    "bundle": (
        "an Evidence Bundle ZIP",
        "it has no signer chain check, reads no novaseal.yaml and has one backend, and "
        "CRLs apply only to the timestamp chain (--tsa-ca-bundle). Pin the signer with "
        "--public-key.",
    ),
    "manifest": (
        "an export manifest",
        "it is checked against --public-key and each member's own seal, and reads its "
        "members from the manifest's folder or --dest.",
    ),
    "sigstore": (
        "the Sigstore backend",
        "it reads only the bundle named by --capsule-id and --home, and the capsule's "
        "signed manifest; the capsule's seal and capture flags are read as they are.",
    ),
    "capsule": (
        "a capsule directory with the local backend",
        "it is checked against its own .seal/ directory, novaseal.yaml and the CA "
        "bundles; it reads no --public-key, --dest, --capsule-id or --home.",
    ),
}


def _verify_path(capsule_dir: Path, backend: str) -> str:
    """The path ``verify_cmd`` dispatches to, in the same order it tests for them."""
    if capsule_dir.suffix == ".zip":
        return "bundle"
    if capsule_dir.is_file() and _is_export_manifest(capsule_dir):
        return "manifest"
    if backend == "sigstore":
        return "sigstore"
    return "capsule"


def _refuse_unhonoured_flags(
    kind: str, *, backend: str, given: dict[str, bool]
) -> None:
    """Exit 2 for every option the *kind* of check this run takes would not read."""
    # An unknown backend on a capsule directory keeps its own "Unknown backend" error.
    given = {**given, "--backend": backend != "local" and kind != "capsule"}
    honoured = set(_HONOURS[kind])
    anchor = _CRL_ANCHOR.get(kind)
    if anchor is not None and given[anchor]:
        honoured |= {"--crl-dir", "--crl-strict"}
    ignored = [flag for flag, on in given.items() if on and flag not in honoured]
    if not ignored:
        return
    noun, why = _PATH_NOTE[kind]
    err_console.print(
        f"[red]Error:[/red] {escape(', '.join(ignored))} does not apply to "
        f"{escape(noun)}: {escape(why)} Nothing was checked with it.",
        soft_wrap=True,
    )
    raise typer.Exit(code=2)


def _read_ledger_pubkey(path: Path, *, strict: bool, capsule_directory: bool) -> bytes:
    """The ``--ledger-pubkey`` PEM, or exit 2 before anything is verified."""
    from novafabric.evidence.signing import verify_with_pem  # noqa: PLC0415

    problem = None
    pem = b""
    if not strict:
        problem = "needs --strict"
    elif not capsule_directory:
        problem = "is supported for capsule directories with the local backend only"
    else:
        try:
            pem = read_regular_bytes(path)
            verify_with_pem(pem, b"", b"")  # raises for a key that cannot verify anything
        except OSError as exc:
            problem = f"cannot be read: {exc}"
        except ValueError:
            problem = "is not an ed25519 public key in PEM format"
    if problem is not None:
        err_console.print(
            f"[red]Error:[/red] --ledger-pubkey {escape(problem)}.", soft_wrap=True
        )
        raise typer.Exit(code=2)
    return pem


def _capture_incomplete_message(capsule_dir: Path) -> str | None:
    """Why an unsealed capsule is incomplete, or None when nothing says it is.

    ``capsule.yaml`` carries ``metadata.capture_incomplete`` until capture writes
    the final manifest, and a capsule with no ``capsule.yaml`` but its streams
    never got that far. Either way the capsule is not merely unsealed. Never
    raises (:mod:`novafabric._capsule_incomplete`).
    """
    from novafabric._capsule_incomplete import (  # noqa: PLC0415
        incomplete_capsule_kind,
        incomplete_capsule_message,
    )

    kind = incomplete_capsule_kind(capsule_dir)
    return None if kind is None else incomplete_capsule_message(kind, capsule_dir)


def _report_removed_seal(capsule_dir: Path, *, json_out: bool) -> None:
    """Exit 1 as tampered when the log says this run was sealed and no record explains it.

    Only a seal deleted outright reads as tampering: no unseal record and no kept seal
    directory. A removal the record explains (``nova redact --force-unseal``), or a kept
    seal nothing names, is left to :func:`_report_unsealed`, which already says it is not
    verified. Returns, without a word, when there is no such finding.
    """
    from novafabric.trust.novaseal.removed_seal import (  # noqa: PLC0415
        removed_seal_finding_here,
    )

    finding = removed_seal_finding_here(capsule_dir)
    if finding is None:
        return
    if json_out:
        _emit_json(
            {
                **_which_capsule(capsule_dir),
                **_no_seal_digest(capsule_dir),
                "valid": False,
                "sealed": False,
                "tampered": True,
                "identity_trust": "none",
                "not_covered_by_seal": None,
                "error": finding,
                "completeness": "not_checked",
            }
        )
    else:
        console.print(f"✗ TAMPERED: {escape(finding)}", soft_wrap=True)
    raise typer.Exit(code=1)


def _report_unsealed(capsule_dir: Path, *, json_out: bool) -> None:
    """Say that a seal was removed from this capsule, and exit 1; else return.

    The record is unsigned: it explains why there is no seal and verifies nothing.
    """
    from novafabric.capsule._unseal import (  # noqa: PLC0415
        UnsealError,
        unseal_state,
    )

    try:
        state = unseal_state(capsule_dir)
    except UnsealError as exc:
        error = f"capsule is not sealed, and {exc}"
        if json_out:
            _emit_json(
                {
                    **_which_capsule(capsule_dir),
                    **_no_seal_digest(capsule_dir),
                    "valid": False,
                    "sealed": False,
                    "identity_trust": "none",
                    "not_covered_by_seal": None,
                    "error": error,
                }
            )
        else:
            console.print(f"[red]✗[/red] {escape(error)}", soft_wrap=True)
        raise typer.Exit(code=1) from None
    if state is None:
        return
    event = state.event
    if state.unexplained or event is None:
        if json_out:
            _emit_json(
                {
                    **_which_capsule(capsule_dir),
                    **_no_seal_digest(capsule_dir),
                    "valid": False,
                    "sealed": False,
                    "unsealed": True,
                    "inconsistent": True,
                    "identity_trust": "none",
                    "not_covered_by_seal": None,
                    "unseal": None,
                    "kept_seals": list(state.unexplained),
                    "error": state.unexplained_message,
                }
            )
        else:
            console.print(
                f"⊘ UNSEALED (inconsistent): {capsule_dir.name} has no seal, and "
                "unseal-record.json does not explain the removed seal at "
                f"{', '.join(state.unexplained)}/; this capsule is not verified.\n"
                "  Who removed it, when and why is not recorded: the record was deleted "
                "or changed, or a command was interrupted.",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
        raise typer.Exit(code=1)
    if json_out:
        _emit_json(
            {
                **_which_capsule(capsule_dir),
                **_no_seal_digest(capsule_dir),
                "valid": False,
                "sealed": False,
                "unsealed": True,
                "identity_trust": "none",
                "not_covered_by_seal": None,
                "unseal": event.model_dump(),
                "error": (
                    "capsule is unsealed: its seal was removed on purpose "
                    "(see unseal-record.json)"
                ),
            }
        )
    else:
        kept = event.evidence_digests_kept_in
        digests_line = f"  Removed evidence_digests kept in: {kept}\n" if kept else ""
        console.print(
            f"⊘ UNSEALED: the NovaSeal seal of {capsule_dir.name} was removed on "
            "purpose; this capsule is not verified.\n"
            f"  Unsealed by: {event.unsealed_by}\n"
            f"  Unsealed at: {event.unsealed_at}\n"
            f"  Reason: {event.reason}\n"
            "  Seal before removal: verified\n"
            f"  Old seal kept at: {event.seal_moved_to}/ (not checked)\n"
            f"{digests_line}"
            "  unseal-record.json is not signed: it says what was done and proves nothing.",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
    raise typer.Exit(code=1)


def _which_capsule(capsule_dir: Path) -> dict[str, str]:
    """The directory a JSON report is about: its name and its path."""
    return {"capsule": capsule_dir.name, **capsule_path_field(capsule_dir)}


def _no_seal_digest(capsule_dir: Path) -> dict[str, Any]:
    """The ``sealed_manifest_digest`` fields of a JSON report about a capsule with no ``.seal``."""
    from novafabric.trust.novaseal.manifest_digest import (  # noqa: PLC0415
        no_seal_digest_fields,
        removed_seal_detail,
    )

    removed = removed_seal_detail(capsule_dir) is not None
    return no_seal_digest_fields(capsule_dir, removed=removed)


def _emit_json(payload: dict[str, Any]) -> None:
    """Print *payload* as JSON on stdout, bypassing the (possibly quiet) rich console."""
    import json

    typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))


@contextmanager
def _seal_config_env(seal_config: str | None) -> Iterator[None]:
    """``--seal-config`` for this command only.

    The profile and Merkle log readers find the file through the environment. Left
    set, it would pin this file's anchors on everything run later in the process.
    """
    if not seal_config:
        yield
        return
    previous = os.environ.get("NOVAFABRIC_SEAL_CONFIG")
    os.environ["NOVAFABRIC_SEAL_CONFIG"] = seal_config
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("NOVAFABRIC_SEAL_CONFIG", None)
        else:
            os.environ["NOVAFABRIC_SEAL_CONFIG"] = previous


def _verify_capsule_dir(
    capsule_dir: Path,
    seal_dir: Path,
    *,
    seal_config: str | None,
    ca_bundle: Optional[Path],
    crl_dir: Optional[Path],
    crl_strict: bool,
    tsa_ca_bundle: Optional[Path],
    json_out: bool,
    strict: bool = False,
    ledger_pem: bytes | None = None,
) -> None:
    """Verify one sealed capsule directory (local backend) and print the report."""

    # Load signing profile for Merkle DB location
    try:
        from novafabric.trust.novaseal.config import SealConfigError, load_signing_profile

        profile = load_signing_profile()
    except SealConfigError as exc:
        if json_out:
            _emit_json(
                {
                    **_which_capsule(capsule_dir),
                    "valid": False,
                    "error": f"NovaSeal config: {exc}",
                }
            )
        console.print(f"[red]NovaSeal config error:[/red] {safe(exc)}")
        raise typer.Exit(code=1)

    configured_tsa = getattr(profile, "tsa_ca_certs", None)
    if (
        crl_dir is not None
        and ca_bundle is None
        and getattr(profile, "ca_bundle", None) is None
        and tsa_ca_bundle is None
        and not (isinstance(configured_tsa, list) and configured_tsa)
    ):
        err_console.print(
            "[red]Error:[/red] --crl-dir needs a CA bundle to build the chain it checks "
            "(pass --ca-bundle / --tsa-ca-bundle or set ca_bundle / tsa_ca_certs in "
            "novaseal.yaml)."
        )
        raise typer.Exit(code=2)

    # Verification is self-contained (audit finding S2): the signature, the
    # timestamp and a carried inclusion proof need nothing but the capsule. The
    # sealer's Merkle log, when this machine has one, is an extra check — never a
    # prerequisite, or an independent auditor could not verify at all.
    if profile is None:
        console.print(
            "[dim]No NovaSeal config on this machine — verifying from the capsule "
            "alone (no local Merkle log).[/dim]"
        )

    # One verification path (audit H1): the trust radar, the dashboard Seal tab
    # and POST /api/runs/{id}/verify call the same function, so they can never
    # call a capsule valid that this command rejects.
    from novafabric.trust.novaseal.capsule_verify import verify_capsule  # noqa: PLC0415
    from novafabric.trust.novaseal.identity_trust import (  # noqa: PLC0415
        IDENTITY_TRUST_STATEMENTS,
    )
    from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
        MerkleLogUnreachableError,
    )

    try:
        report = verify_capsule(
            capsule_dir,
            profile,
            ca_bundle=ca_bundle,
            crl_dir=crl_dir,
            crl_strict=crl_strict,
            tsa_ca_bundle=tsa_ca_bundle,
        )
    except MerkleLogUnreachableError as exc:
        # Nothing was established about the capsule: neither a pass nor a tamper finding.
        if json_out:
            _emit_json({**_which_capsule(capsule_dir), "valid": False, "error": str(exc)})
        console.print(f"[red]Not verified:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from None
    attached: tuple[str, ...] = ()
    if ledger_pem is not None and report.valid:
        from novafabric.trust.ledger._attachment import (  # noqa: PLC0415
            verified_ledger_files,
        )

        verified = set(verified_ledger_files(capsule_dir, ledger_pem))
        attached = tuple(rel for rel in report.binding.unlisted if rel in verified)
        # Everything below (text, --strict claims, JSON) reads the binding.
        unlisted = tuple(rel for rel in report.binding.unlisted if rel not in verified)
        report = replace(report, binding=replace(report.binding, unlisted=unlisted))
    result = report.result
    binding = report.binding
    capsule_id = report.log_entry_capsule_id
    capsule_id_ok = report.capsule_id_ok
    chain_check = report.chain_check
    chain_ok = report.chain_ok
    tsa_check = report.tsa_check

    # Print results
    console.print(f"\n[bold]NovaSeal verification:[/bold] {escape(capsule_dir.name)}")
    _print_check("Signature (DSSE ECDSA P-256)", result.signature_ok)
    if result.pae_encoding == "legacy-le64":
        # Sealed through v0.102.x over a non-standard PAE: still valid evidence,
        # but a stock DSSE verifier (in-toto, cosign, Rekor) will reject it.
        console.print(
            "    [yellow]⚠ legacy envelope:[/yellow] signed over the pre-spec PAE "
            "(NovaFabric ≤ v0.102.x) — verifies with NovaFabric, not with stock "
            "DSSE tooling. Re-seal to obtain a DSSE v1 envelope."
        )
    if result.signing_intent is not None:
        console.print(f"    Intent: {escape(result.signing_intent.value)}")
    if result.timestamp_ok is None:
        # Timestamping is opt-in, so a missing token still verifies — but it is
        # reported as absent (timestamp_ok=None), never as a passed check (ADR-0301).
        console.print(
            "  [yellow]⊘[/yellow] Timestamp (RFC 3161): "
            "[yellow]NOT PRESENT[/yellow] (no tsa_url configured, or TSA unavailable) "
            "— no trusted time"
        )
    else:
        _print_timestamp(result)
    _print_log_inclusion(result.log_inclusion, result.log_notes)
    _print_sealer_log(result.sealer_log)
    binding_ok = _print_capsule_binding(binding)
    if attached:
        console.print(
            f"    [green]verified post-seal attachment[/green] (.ledger/, {len(attached)} "
            "files): its checkpoint names this seal and is signed with --ledger-pubkey",
            soft_wrap=True,
        )
    # Issue #74: name the first evidence file the seal no longer matches. The
    # seal holds one digest per file, so a record index is claimed only for
    # records appended after the sealed bytes.
    from novafabric.trust.novaseal.first_divergence import (  # noqa: PLC0415
        binding_first_divergence,
        format_binding_first_divergence,
    )

    # A signer the CA bundle rejected could have signed any prefix, so its digest
    # does not show which records were appended.
    chain_passed = chain_check is None or chain_check.ok
    first_divergence = binding_first_divergence(
        binding, capsule_dir, signature_ok=result.signature_ok and chain_passed
    )
    for line in (
        format_binding_first_divergence(first_divergence) if first_divergence else []
    ):
        # markup=False: the path is a capsule file name, which may contain "[".
        console.print(f"    {line}", markup=False, highlight=False)
    if chain_check is not None:
        _print_check("Signer certificate chain (CA bundle)", chain_check.ok)
        console.print(f"    {safe(chain_check.reason)}")
        for line in _revocation_lines(chain_check.revocation):
            console.print("    " + line)
    tsa_ok = _print_tsa_check(_tsa_lines(tsa_check) if tsa_check is not None else None)
    if not capsule_id_ok:
        _print_check("Log-entry capsule_id matches the signed payload", False)
        console.print(
            f"    [red]log-entry.json says[/red] {safe(capsule_id)}\n"
            f"    [red]signed payload hashes to[/red] {safe(report.derived_capsule_id)}"
        )

    _print_identity(result)

    # A capture that recorded tampering by its workload is not trustworthy
    # evidence, however good its seal: the seal signs that record.
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        capture_tampered_error,
        special_entry_errors,
    )

    tamper_errors = (
        [capture_tampered_error(report.capture_tampered)]
        if report.capture_tampered is not None
        else []
    )
    if report.capture_tampered is not None:
        _print_check("Capture integrity (no workload tampering recorded)", False)
    # A link or special file in the directory now: planted after the capture's
    # sweep or after sealing. Never followed, and never valid.
    special_errors = special_entry_errors(report.special_entries)
    if report.special_entries:
        _print_check("No links or special files in the capsule", False)
    # A sound seal over a capture that stopped part way is still incomplete evidence.
    incomplete_errors: list[str] = []
    if report.capture_incomplete:
        from novafabric._capsule_incomplete import (  # noqa: PLC0415
            incomplete_capsule_message,
        )

        incomplete_errors.append(incomplete_capsule_message("marker"))
        _print_check("Capture finished (the manifest is the final one)", False)
    all_errors = [
        *result.errors,
        *report.errors,
        *tamper_errors,
        *special_errors,
        *incomplete_errors,
    ]
    if all_errors:
        console.print()
        for err in all_errors:
            console.print(f"  [red]✗[/red] {safe(err)}")

    console.print()
    console.print(str(result))
    # A seal shows that files are as sealed, never that every event was written.
    console.print(
        "  [yellow]⊘[/yellow] Completeness: [yellow]UNKNOWN[/yellow] — a seal does not "
        "show that every event of the run was recorded",
        soft_wrap=True,
    )

    overall_ok = report.valid
    claims = report.strict_claims()
    if strict:
        _print_strict(claims, attached=bool(attached))
    if json_out:
        from novafabric.trust.novaseal.manifest_digest import (  # noqa: PLC0415
            report_digest_fields,
        )

        ledger_field = (
            {} if ledger_pem is None else {"verified_post_seal_attachments": list(attached)}
        )
        incomplete_field = {"capture_incomplete": True} if report.capture_incomplete else {}
        _emit_json(
            {
                **ledger_field,
                **incomplete_field,
                **_which_capsule(capsule_dir),
                "sealed": True,
                # Additive: the manifest this report is about, from the read whose
                # signature was checked (the MCP evidence server's fields).
                **report_digest_fields(report),
                "valid": overall_ok,
                "completeness": "not_checked",
                "strict": strict,
                "unanchored_claims": claims,
                "timestamp_trust": result.timestamp_trust,
                "timestamp_gen_time": result.timestamp_gen_time,
                "tsa_subject": result.tsa_subject,
                "sealer_log": result.sealer_log,
                "signature_ok": result.signature_ok,
                "pae_encoding": result.pae_encoding,
                "timestamp_ok": result.timestamp_ok,
                "timestamp_present": result.timestamp_present,
                "timestamp_strict": result.timestamp_strict,
                "log_integrity_ok": result.log_integrity_ok,
                "log_inclusion": result.log_inclusion,
                "log_notes": list(result.log_notes),
                "capsule_binding_ok": binding_ok,
                # Additive: which manifest the seal binds, and the unsealed
                # substitutes (manifest files, signed refs) that failed it.
                "manifest_file": binding.manifest_name,
                "unsealed_manifests": list(binding.unsealed_manifests),
                "unsealed_refs": list(binding.unsealed_refs),
                # Additive: the files the text report calls "not covered by the seal".
                # null, not [], when the per-file check did not run.
                "not_covered_by_seal": (
                    list(binding.unlisted) if binding.digests_present else None
                ),
                "binding_errors": binding.failure_reasons(),
                # Additive (issue #74): first modified/missing evidence file, or
                # null; index is null unless records were provably appended.
                "first_divergence": first_divergence,
                "capsule_id_ok": capsule_id_ok,
                "ca_chain_checked": chain_check is not None,
                "ca_chain_ok": chain_ok if chain_check is not None else None,
                # Additive (ADR-0327): the trusted timestamp the chain was validated
                # at, or null when it was validated at the time of verification.
                "ca_chain_validated_at": (
                    chain_check.validated_at if chain_check is not None else None
                ),
                "tsa_chain_checked": tsa_check is not None,
                "tsa_chain_ok": tsa_ok if tsa_check is not None else None,
                "identity_trust": result.identity_trust,
                "identity_statement": IDENTITY_TRUST_STATEMENTS[result.identity_trust],
                "signer_subject": result.signer_subject,
                "local_seal_identity": result.local_seal_identity,
                "signing_intent": (
                    result.signing_intent.value if result.signing_intent is not None else None
                ),
                "capture_tampered": report.capture_tampered,
                "special_entries": list(report.special_entries),
                "errors": all_errors,
            }
        )

    if strict and overall_ok and claims:
        # Verified, but not to the anchored standard --strict asked for. Not a
        # seal failure, so no ADR-0192 critical alert.
        raise typer.Exit(code=1)
    if not overall_ok:
        # ADR-0192 wired source: the evidence guarantee itself failed, so
        # this is `critical` — the run can no longer be proven.
        from novafabric.events.sources import (  # noqa: PLC0415
            emit_seal_verify_failed_alert,
        )

        emit_seal_verify_failed_alert(
            capsule_id=capsule_id,
            errors=all_errors,
            signature_ok=result.signature_ok,
            capsule_dir=str(capsule_dir.resolve()),
            claimed_run_id=_manifest_run_id(capsule_dir),
            first_divergence=first_divergence,
        )
        raise typer.Exit(code=1)


#: A run id is a short ref; anything else in capsule.yaml's ``run_id`` is not
#: forwarded into an alert. No ``/``, and never only dots: ``.`` or ``..`` as a
#: path segment would resolve ``/api/runs/..`` to another API route.
_RUN_ID_RE = re.compile(r"^(?!\.+\Z)[A-Za-z0-9._:@-]{1,200}\Z")


def _manifest_run_id(capsule_dir: Path) -> str | None:
    """The ``run_id`` the capsule's own ``capsule.yaml`` records, or None (issue #276).

    Best-effort and never raises: a missing, linked, oversized or unparsable
    manifest — or a value that is not a plain ref — means the alert carries no
    run id. The seal that just failed no longer vouches for this manifest, so
    a tampered capsule can name any run: the alert carries it as
    ``claimed_run_id`` and the dashboard labels it unverified.
    """
    try:

        from novafabric import _bounded_yaml  # noqa: PLC0415
        from novafabric._capsule_fs import read_capsule_text  # noqa: PLC0415

        # read_capsule_text follows no link and refuses special or oversized
        # files; any refusal is simply "no run id" here (the verify report
        # above already names a linked or special entry).
        text = read_capsule_text(
            capsule_dir, "capsule.yaml", operation="nova verify", max_bytes=1 << 20
        )
        data = _bounded_yaml.safe_load(text)
    except Exception:  # noqa: BLE001 — the alert must still fire without a run id
        return None
    run_id = data.get("run_id") if isinstance(data, dict) else None
    if isinstance(run_id, str) and _RUN_ID_RE.match(run_id):
        return run_id
    return None


def _print_identity(result: Any) -> None:
    """Print the signer trust level (ADR-0301) — never stronger than what was checked."""
    from novafabric.trust.novaseal.identity_trust import (  # noqa: PLC0415
        IDENTITY_NONE,
        IDENTITY_SELF_ASSERTED,
        IDENTITY_TRUST_HEADLINES,
        IDENTITY_TRUST_STATEMENTS,
    )

    level = result.identity_trust
    if level == IDENTITY_NONE:
        colour = "red"
    elif level == IDENTITY_SELF_ASSERTED:
        colour = "yellow"
    else:
        colour = "green"
    console.print(
        f"  [bold]Signer identity:[/bold] "
        f"[{escape(colour)}]{escape(IDENTITY_TRUST_HEADLINES[level])}"
        f"[/{escape(colour)}] (identity_trust={escape(level)})"
    )
    console.print(f"    {escape(IDENTITY_TRUST_STATEMENTS[level])}")
    if result.signer_subject and level == IDENTITY_SELF_ASSERTED:
        if result.local_seal_identity:
            console.print(
                "    certificate: NovaFabric local seal identity (`nova seal init`); pin "
                "its CA with --ca-bundle for continuity across key rotations"
            )
        else:
            console.print(
                f"    certificate subject (unverified claim): {escape(result.signer_subject)} "
                "— pass --ca-bundle to check it"
            )


def _tsa_chain_check(
    token: bytes | None,
    expected_digest: bytes,
    anchor_paths: list[Path],
    *,
    crl_dir: Path | None = None,
    crl_strict: bool = False,
) -> tuple[bool, str, list[str]]:
    """TSA chain check (ADR-0070 §1) as ``(ok, reason, lines to print)``.

    The check itself is ``capsule_verify.tsa_chain_check``; this renders it.
    """
    from novafabric.trust.novaseal.capsule_verify import tsa_chain_check  # noqa: PLC0415

    return _tsa_lines(
        tsa_chain_check(
            token, expected_digest, anchor_paths, crl_dir=crl_dir, crl_strict=crl_strict
        )
    )


def _tsa_lines(check: Any) -> tuple[bool, str, list[str]]:
    """Render an ``AnchorCheck`` from a TSA chain check as Rich markup, its values escaped."""
    lines: list[str] = []
    if check.gen_time is not None:
        lines.append(f"genTime: {safe(check.gen_time)}")
    if check.signer_subject is not None:
        lines.append(f"TSA signer: {safe(check.signer_subject)}")
    if check.chain_subjects:
        lines.append("chain: " + safe(" <- ".join(check.chain_subjects)))
    lines.extend(_revocation_lines(check.revocation))
    return check.ok, check.reason, lines


def _print_tsa_check(check: tuple[bool, str, list[str]] | None) -> bool:
    """Print the TSA trust-chain block; return ``False`` only on a failed check.

    ``None`` means no TSA anchors were given or configured: nothing is printed (the
    soft ``Timestamp (RFC 3161): NOT PRESENT`` line already covers a missing token).
    """
    if check is None:
        return True
    ok, reason, lines = check
    label = "TSA certificate chain (RFC 3161, TSA CA bundle)"
    _print_check(label, ok)
    console.print(f"    {safe(reason)}")
    for line in lines:  # markup, with the values in it escaped
        console.print("    " + line)
    return ok


def _revocation_lines(revocation: Any) -> list[str]:
    """Render a ``RevocationCheckResult`` as Rich markup lines, its values escaped."""
    if revocation is None:
        return []
    mode = "strict" if revocation.strict else "soft-fail"
    lines = [f"Revocation (CRL, offline, {mode}):"]
    colours = {"good": "green", "revoked": "red"}
    for cert in revocation.certificates:
        status = cert.status.value
        colour = colours.get(status, "red" if revocation.strict else "yellow")
        label = status.upper() if status in colours else f"WARNING {status}"
        if status not in colours and revocation.strict:
            label = f"FAIL {status}"
        lines.append(f"  [{colour}]{label}[/{colour}] {safe(cert.subject)}: {safe(cert.detail)}")
    for finding in revocation.findings:
        lines.append(f"  [yellow]skipped[/yellow] {safe(finding.source)}: {safe(finding.message)}")
    return lines


def _shown(rel: Any) -> str:
    """A capsule-relative path as one safe, markup-free line (display only)."""
    return escape(one_line(rel, PATH_LIMIT))


def _print_capsule_binding(binding: Any) -> bool:
    """Print the ADR-0251 binding checks. Returns False if the capsule is unbound."""
    name = binding.manifest_name
    label = f"Manifest binding ({name} == signed payload)"
    if not binding.manifest_present:
        console.print(
            "  [yellow]⊘[/yellow] Manifest binding: "
            "[yellow]NOT PRESENT[/yellow] (no manifest file to compare)"
        )
    elif binding.manifest_ok and not binding.unsealed_manifests:
        _print_check(label, True)
    else:
        _print_check(label, False)
        if binding.differing_keys:
            keys = ", ".join(binding.differing_keys[:8])
            more = len(binding.differing_keys) - 8
            console.print(
                f"    [red]{name} disagrees with the signed payload:[/red] {keys}"
                + (f" (+{more} more)" if more > 0 else "")
            )
    # A manifest-named file or a signed ref's target the seal does not cover is a
    # substitute every reader would trust: a failure, never "not covered" noise.
    for reason in binding.reasons:
        console.print(f"  [red]✗[/red] {safe(reason)}")

    if not binding.digests_present:
        console.print(
            "  [yellow]⊘[/yellow] Evidence binding: "
            "[yellow]NOT PRESENT[/yellow] (sealed before evidence_digests)"
        )
    elif binding.digests_ok:
        _print_check("Evidence binding (per-file sha256)", True)
    else:
        _print_check("Evidence binding (per-file sha256)", False)
        for rel in binding.mismatched:
            console.print(f"    [red]modified:[/red] {_shown(rel)}")
        for rel in binding.missing:
            console.print(f"    [red]missing:[/red] {_shown(rel)}")

    if binding.unlisted:
        console.print(
            f"    [yellow]not covered by the seal ({len(binding.unlisted)}):[/yellow] "
            + ", ".join(_shown(rel) for rel in binding.unlisted[:5])
            + (" …" if len(binding.unlisted) > 5 else "")
        )
    for err in binding.errors:
        console.print(f"  [red]✗[/red] {escape(err)}")
    return bool(binding.ok)


def _is_export_manifest(path: Path) -> bool:
    """True if *path* looks like an ADR-0141 export-manifest.json."""
    import json

    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and "export_id" in data and "batch_digest" in data


def _verify_export_manifest_cli(
    manifest_path: Path, *, public_key: Path | None, dest: str | None, strict: bool = False
) -> None:
    """Verify an export manifest offline: signature, batch digest, every member."""
    from novafabric.export_blob.service import VerifyStatus, verify_export_manifest

    if public_key is None:
        err_console.print(
            "[red]Error:[/red] --public-key <pem> is required to verify an "
            "export manifest (the signer's ed25519 public key, obtained "
            "out-of-band or via `nova export-blob --public-key-out`)."
        )
        raise typer.Exit(code=1)
    try:
        pem = read_regular_bytes(public_key)
    except OSError as exc:
        err_console.print(
            f"[red]Error:[/red] cannot read --public-key: {escape(str(exc))}", soft_wrap=True
        )
        raise typer.Exit(code=1)

    report = verify_export_manifest(manifest_path, pem, dest_override=dest)

    console.print(
        f"\n[bold]Export manifest verification:[/bold] {escape(str(manifest_path))}", soft_wrap=True
    )
    invalid = report.status is VerifyStatus.INVALID
    _print_check("Signature (DSSE ed25519) + batch digest", not invalid)
    _print_check(
        f"Members at destination ({report.members_ok}/{report.members_total})",
        report.status is VerifyStatus.VALID,
    )
    if report.read_from:
        console.print(f"  blobs read from: {escape(visible(report.read_from))}", soft_wrap=True)
    for problem in report.problems:
        console.print(f"  [red]✗[/red] {escape(problem)}", soft_wrap=True)
    if report.linked:
        console.print(f"  [yellow]![/yellow] {escape(visible(report.linked))}", soft_wrap=True)
    for note in [*report.notes, *report.flags]:
        console.print(f"  [yellow]![/yellow] {escape(note)}", soft_wrap=True)
    for folder in report.left_out:
        console.print(
            f"  [yellow]![/yellow] not in this batch, left out by the export: {escape(folder)}",
            soft_wrap=True,
        )
    if report.unsealed:
        console.print(
            f"  [yellow]![/yellow] {safe(report.unsealed)} of {safe(report.members_total)} "
            "members carry no seal: their content was not checked against one",
            soft_wrap=True,
        )
    color = {"VALID": "green", "INCOMPLETE": "yellow", "INVALID": "red"}[report.status.value]
    console.print(f"\n[{escape(color)}]{escape(report.status.value)}[/{escape(color)}]")
    if report.status is not VerifyStatus.VALID:
        raise typer.Exit(code=1)
    if strict and report.notes:
        console.print(
            "[red]✗[/red] --strict: a member holds what its seal does not cover "
            "(files-not-covered)",
            soft_wrap=True,
        )
    if strict and report.flags:
        console.print(
            "[red]✗[/red] --strict: a member carries a capture flag "
            "(capture_incomplete or capture_tampered)",
            soft_wrap=True,
        )
    if strict and report.linked:
        console.print(
            "[red]✗[/red] --strict: a blob here is a link to bytes this folder does not hold",
            soft_wrap=True,
        )
    if strict and (report.notes or report.flags or report.linked):
        raise typer.Exit(code=1)


def _print_check(label: str, ok: bool) -> None:
    icon = "[green]✓[/green]" if ok else "[red]✗[/red]"
    status = "[green]OK[/green]" if ok else "[red]FAIL[/red]"
    console.print(f"  {icon} {escape(label)}: {status}")


def _print_timestamp(result: Any) -> None:
    """Print a present token's line: integrity, and whether its *time* is trusted."""
    from novafabric.trust.novaseal import (  # noqa: PLC0415
        TIMESTAMP_TRUST_ANCHORED,
        TIMESTAMP_TRUST_UNANCHORED,
    )

    if result.timestamp_trust == TIMESTAMP_TRUST_ANCHORED:
        _print_check("Timestamp (RFC 3161)", True)
        console.print("    TSA chain verified against your TSA trust anchors — trusted time")
    elif result.timestamp_trust == TIMESTAMP_TRUST_UNANCHORED:
        console.print(
            "  [yellow]⚠[/yellow] Timestamp (RFC 3161): [yellow]UNANCHORED[/yellow] — token "
            "intact and bound to this envelope; its time is NOT trusted"
        )
        claimed = result.timestamp_gen_time or "(unknown)"
        tsa = result.tsa_subject or "(unknown)"
        console.print(
            f"    claims genTime {escape(claimed)} from TSA {escape(repr(tsa))} — unverified: "
            f"anyone can mint a "
            "TSA certificate and sign any time. Pass --tsa-ca-bundle (or set tsa_ca_certs) "
            "to anchor it"
        )
    else:
        _print_check("Timestamp (RFC 3161)", bool(result.timestamp_ok))
    if result.timestamp_ok and not result.timestamp_strict:
        console.print(
            "    [yellow]⚠ structural check only:[/yellow] the token could not be "
            "parsed strictly, so its TSA signature and imprint binding were not fully "
            "verified"
        )


def _print_sealer_log(sealer_log: str) -> None:
    """Warn when the sealer's log exists only under a newer root version (ADR-0313)."""
    from novafabric.trust.novaseal import SEALER_LOG_OTHER_VERSION  # noqa: PLC0415

    if sealer_log == SEALER_LOG_OTHER_VERSION:
        console.print(
            "  [yellow]⚠[/yellow] Sealer's log: [yellow]UNVERIFIED[/yellow] "
            "(sealer_log=unverifiable-other-version) — this host's log is a newer root "
            "version and cannot confirm or refute this capsule; list the retired log in "
            "previous_merkle_dbs"
        )


def _print_strict(claims: list[str], *, attached: bool = False) -> None:
    """Report the --strict verdict: the unanchored claims a pass would rest on,
    and whether the capsule holds files the seal does not cover."""
    from novafabric.trust.novaseal.capsule_verify import FILES_NOT_COVERED  # noqa: PLC0415

    if not claims:
        covered = "is covered by the seal"
        if attached:
            covered += " or by the verified post-seal attachment"
        console.print(
            f"  [green]✓[/green] Strict: every passing claim is anchored and every file "
            f"{escape(covered)}",
            soft_wrap=attached,
        )
        return
    unanchored = [c for c in claims if c != FILES_NOT_COVERED]
    if unanchored:
        console.print(
            "  [red]✗[/red] Strict: [red]FAIL[/red] — passing checks rest on unanchored "
            f"claims: {safe(', '.join(unanchored))}"
        )
    if FILES_NOT_COVERED in claims:
        console.print(
            "  [red]✗[/red] Strict: [red]FAIL[/red] — the capsule holds files the seal "
            f"does not cover ({safe(FILES_NOT_COVERED)})"
        )


def _print_log_inclusion(status: str, notes: list[str]) -> None:
    """Print the Merkle inclusion outcome (see ``verify_seal_dir``)."""
    if status == "local-log":
        _print_check("Merkle log inclusion", True)
        console.print("    checked against the local (sealer's) Merkle log")
    elif status == "carried-proof":
        _print_check("Merkle log inclusion", True)
        console.print(
            "    inclusion proof carried in the capsule; the tree head it proves against "
            "is not independently anchored"
        )
    elif status == "not-checked":
        console.print(
            "  [yellow]⊘[/yellow] Merkle log inclusion: [yellow]NOT CHECKED[/yellow] — "
            "log not available, inclusion not checked"
        )
        console.print(
            "    this capsule carries no inclusion proof (sealed by NovaFabric ≤ v0.102.x) "
            "and its entry is not in a local Merkle log; verify with the sealer's log "
            "(--seal-config) for this check"
        )
    else:
        _print_check("Merkle log inclusion", False)


def _verify_sigstore(
    capsule_dir: Path,
    *,
    capsule_id: str,
    home: str,
) -> None:
    """Verify a Sigstore bundle for *capsule_dir*.

    Looks up the bundle at ``<home>/sigstore/<capsule_id>.bundle.json``
    and verifies it against the capsule manifest.  If no bundle is found,
    falls back gracefully with an explanatory message and exits 1.
    """
    # Check sigstore package is installed
    try:
        import sigstore  # noqa: F401  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        err_console.print(
            "[red]Error:[/red] Sigstore backend requires: "
            r"pip install novafabric\[sigstore]"
        )
        raise typer.Exit(code=1)

    import hashlib

    from novafabric.trust.novaseal.sigstore_signer import (
        SigstoreBundleStore,
        SigstoreSigner,
        TrustRootUnavailableError,
        air_gapped,
    )
    from novafabric.trust.trust_flags import capsule_trust_flags

    home_path = Path(home) if home else _nf_paths.nova_home()

    # Determine capsule_id: use provided or compute from manifest
    effective_capsule_id = capsule_id
    manifest_bytes: bytes | None = None

    if capsule_dir.exists():
        # The one definition of what a capsule's Sigstore signature covers, shared
        # with the serve sign/verify routes (review serve-12). It now includes
        # capsule.yaml, which a current capture carries instead of manifest.json.
        from novafabric.trust.novaseal.sigstore_signer import (  # noqa: PLC0415
            sigstore_signing_payload,
        )

        payload = sigstore_signing_payload(capsule_dir)
        if payload is not None:
            manifest_bytes = payload[1]
            if not effective_capsule_id:
                effective_capsule_id = hashlib.sha256(manifest_bytes).hexdigest()

    if not effective_capsule_id:
        err_console.print(
            "[red]Error:[/red] Cannot determine capsule ID. "
            "Provide --capsule-id or point to a capsule directory with manifest.json."
        )
        raise typer.Exit(code=1)

    bundle_dict = SigstoreBundleStore.load_bundle(effective_capsule_id, home_path)
    if bundle_dict is None:
        err_console.print(
            f"[red]Error:[/red] No Sigstore bundle found for capsule "
            f"{safe(repr(effective_capsule_id))}. "
            f"Run [bold]nova seal sign --backend sigstore[/bold] first."
        )
        raise typer.Exit(code=1)

    # Verify bundle; artifact_bytes defaults to manifest if available
    artifact_bytes = manifest_bytes or effective_capsule_id.encode("utf-8")
    signer = SigstoreSigner()
    dir_name = capsule_dir.name if capsule_dir != Path("") else effective_capsule_id
    try:
        result = signer.verify_bundle(bundle_dict, artifact_bytes)
    except TrustRootUnavailableError as exc:
        hint = "" if air_gapped() else " Run this again with network access."
        err_console.print(
            f"NOT CHECKED: {dir_name} is not verified: no Sigstore trust root, so the "
            f"signature was not judged.{hint} ({exc})",
            style="yellow",
            markup=False,
        )
        raise typer.Exit(code=3) from exc

    console.print(f"\n[bold]Sigstore verification:[/bold] {escape(dir_name)}")
    if result.trust_root_cached:
        console.print(
            "[yellow]Used the cached trust root; a fresh one was not fetched.[/yellow]"
        )
    _print_check("Sigstore bundle signature + Rekor inclusion", result.valid)
    # The signature covers the manifest alone; these say what the capsule itself shows.
    flags = capsule_trust_flags(capsule_dir) if capsule_dir.is_dir() else None
    problems = flags.problems() if flags is not None else []
    seal_line = flags.seal_line() if flags else "Capsule seal: not checked (no capsule directory)"
    console.print(f"    {escape(seal_line)}", soft_wrap=True)
    if result.identity:
        console.print(f"    Identity: {escape(result.identity)}")
    if result.rekor_log_index is not None:
        console.print(f"    Rekor log index: {escape(result.rekor_log_index)}")

    if result.error:
        console.print()
        console.print(f"  [red]✗[/red] {safe(result.error)}")

    for problem in problems:
        console.print(f"  [red]✗[/red] {escape(problem)}", soft_wrap=True)

    console.print()
    console.print(str(result))

    if not result.valid or problems:
        raise typer.Exit(code=1)


def _archive_text(value: object) -> str:
    """An archive's own text for the report: controls spelled out, no console markup."""
    return escape(visible(value))


def _verify_evidence_bundle(
    bundle_path: Path,
    *,
    tsa_ca_bundle: Path | None = None,
    crl_dir: Path | None = None,
    crl_strict: bool = False,
    public_key: Path | None = None,
    pq_public_key: Path | None = None,
    json_out: bool = False,
) -> None:
    """Run the bundle's verification recipe: digests, manifest_hash, signatures, subjects.

    With ``tsa_ca_bundle`` (ADR-0070 §1, experimental) the bundle's
    ``manifest.dsse.tsr`` is also verified against that TSA CA — signature, EKU,
    chain at genTime, and a message imprint equal to SHA-256 of
    ``attestations/run.intoto.json`` (what ``nova export evidence`` timestamps).

    ``manifest.json`` lists each packaged file with its ``sha256``, and the
    manifest itself carries a ``manifest_hash`` over the artifact list. Checking
    both is what turns "we wrote the hashes down" into a verification: a single
    edited byte anywhere in the bundle changes one digest and is reported by
    name. Every attestation's DSSE signature is verified under the key the bundle
    ships, and its subject is checked against the manifest
    (:func:`novafabric.evidence.bundle_verify.verify_bundle_signatures`); with
    ``public_key`` the signer must also be that key. Exits 1 on any failure.

    With ``json_out`` one JSON object is printed instead of the text report (see
    :func:`_bundle_report`); the exit codes are the same.
    """
    import zipfile

    from novafabric.evidence.bundle_verify import (
        ARCHIVE_OPEN_ERRORS,
        DEFAULT_MAX_MEMBERS,
        DEFAULT_MAX_UNCOMPRESSED_BYTES,
        BundleArchiveError,
        TrustedKeysError,
        load_trusted_public_keys,
        verify_bundle_archive,
    )
    from novafabric.evidence.pq_signature import sidecar_path, verify_bundle_pq

    trusted_pems: list[bytes] = []
    if public_key is not None:
        # The loader the server's trust list uses: a regular file, bounded, every
        # block an Ed25519 public key. A malformed key was a traceback from deep
        # inside verification (review trust-evidence-15).
        try:
            trusted_pems = load_trusted_public_keys(public_key)
        except TrustedKeysError as exc:
            if json_out:
                _emit_json(_bundle_refusal(f"cannot use --public-key: {exc}"))
            else:
                console.print(
                    f"[red]Error:[/red] cannot use --public-key: {escape(str(exc))}",
                    soft_wrap=True,
                )
            raise typer.Exit(code=1) from None
    try:
        zf = zipfile.ZipFile(bundle_path)
    except ARCHIVE_OPEN_ERRORS as exc:
        reason = str(exc)
        member = None
        if isinstance(exc, UnicodeDecodeError):
            # The one open error that carries the member's name: its raw bytes,
            # which ``repr`` keeps printable.
            reason = f"member name {exc.object[:200]!r} is not valid UTF-8"
        elif isinstance(exc, NotImplementedError):
            # ``zipfile`` raises before it attaches the entry's name: read it from
            # the central directory.
            member = _newer_version_member(bundle_path)
        if json_out:
            _emit_json(_bundle_refusal(f"not a readable ZIP ({reason})", member=member))
        else:
            named = f"; member {member}" if member is not None else ""
            console.print(
                f"[red]Error:[/red] not a readable ZIP: {_archive_text(bundle_path)} "
                f"({_archive_text(reason + named)})",
                soft_wrap=True,
            )
        raise typer.Exit(code=1) from exc

    # One verifier for the CLI and `POST /api/evidence/{bundle_id}/verify`, so the two
    # can never reach different verdicts on the same bundle.
    with zf:
        try:
            outcome = verify_bundle_archive(
                zf,
                trusted_public_pems=trusted_pems,
                max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                max_members=DEFAULT_MAX_MEMBERS,
            )
        except BundleArchiveError as exc:
            if json_out:
                _emit_json(_bundle_refusal(f"{bundle_path.name}: {exc}"))
            else:
                console.print(
                    f"[red]Error:[/red] {_archive_text(f'{bundle_path}: {exc}')}",
                    soft_wrap=True,
                )
            raise typer.Exit(code=1) from exc
        names = set(zf.namelist())
        tsa_check = (
            _bundle_tsa_check(zf, names, tsa_ca_bundle, crl_dir=crl_dir, crl_strict=crl_strict)
            if tsa_ca_bundle is not None
            else None
        )

    pq_check = (
        verify_bundle_pq(bundle_path, pq_public_key) if pq_public_key is not None else None
    )
    pq_ok = pq_check is None or pq_check.ok
    pq_unchecked = pq_check is None and sidecar_path(bundle_path).exists()

    if json_out:
        report = _bundle_report(outcome, tsa_check, public_key_given=public_key is not None)
        # Only when asked for or present, so other reports are unchanged.
        if pq_check is not None or pq_unchecked:
            report["pq_signature"] = {
                "checked": pq_check is not None,
                "ok": pq_check.ok if pq_check is not None else None,
                "error": pq_check.detail or None if pq_check is not None else None,
            }
            report["valid"] = bool(report["valid"] and pq_ok)
        _emit_json(report)
        if not report["valid"]:
            raise typer.Exit(code=1)
        return

    signed = outcome.signatures
    console.print(f"\nEvidence Bundle verification: {_archive_text(bundle_path.name)}")
    console.print(f"  bundle_id: {_archive_text(outcome.manifest.get('bundle_id', '(none)'))}")
    console.print(f"  artifacts: {escape(outcome.artifact_count)}")
    _print_check(f"Artifact digests ({outcome.artifact_count} recomputed)", outcome.digests_ok)
    for rel in outcome.modified:
        console.print(f"    [red]✗ modified:[/red] {_archive_text(rel)}")
    if outcome.missing:
        _print_check(f"All listed artifacts present ({len(outcome.missing)} missing)", False)
        for rel in outcome.missing:
            console.print(f"    [red]✗ missing:[/red] {_archive_text(rel)}")
    else:
        _print_check("All listed artifacts present", True)
    if outcome.unlisted:
        _print_check(f"No unlisted files ({len(outcome.unlisted)} extra)", False)
        for rel in outcome.unlisted:
            console.print(f"    [red]✗ not in manifest:[/red] {_archive_text(rel)}")
    else:
        _print_check("No unlisted files", True)
    for rel in outcome.duplicate_members:
        console.print(f"    [red]✗ duplicate archive member:[/red] {_archive_text(rel)}")
    for reason in outcome.container_problems:
        _print_check(reason, False)

    _print_check("manifest_hash matches the manifest", signed.manifest_hash_ok)
    _print_check(
        f"Attestation signatures ({signed.attestations_checked} verified)",
        signed.attestations_checked > 0 and not signed.bad_signatures and not signed.unsigned,
    )
    for rel in signed.bad_signatures:
        console.print(f"    [red]✗ bad signature:[/red] {_archive_text(rel)}")
    for rel in signed.unsigned:
        console.print(f"    [red]✗ unsigned attestation:[/red] {_archive_text(rel)}")
    _print_check("Attestation subjects match the manifest", not signed.bad_subjects)
    for rel in signed.bad_subjects:
        console.print(f"    [red]✗ subject:[/red] {_archive_text(rel)}")
    for err in signed.errors:
        console.print(f"    [red]✗[/red] {_archive_text(err)}")
    _print_members(outcome)
    if outcome.incomplete_captures:
        _print_check("Capture finished (the manifest is the final one)", False)
        for line in outcome.incomplete_errors():
            console.print(f"    [red]✗[/red] {_archive_text(line)}", soft_wrap=True)
    for note in (*signed.seal_notes, *outcome.name_warnings):
        console.print(f"  [yellow]![/yellow] {_archive_text(note)}", soft_wrap=True)
    _print_scope(outcome)
    if public_key is not None:
        _print_check("Signer is the --public-key", not signed.signer_not_trusted)
    elif signed.signer_fingerprints:
        console.print(
            "  [yellow]![/yellow] signer not pinned: signatures verify under the key shipped "
            f"in the bundle ({safe(', '.join(signed.signer_fingerprints))}); pass --public-key "
            "to require a known signer"
        )
    tsa_ok = _print_tsa_check(tsa_check)
    if tsa_check is None and outcome.has_timestamp_token:
        # Not checked at all without anchors: say so rather than staying silent, so
        # the bundle's token is never read as a verified, trusted time.
        console.print(
            "  [yellow]⚠[/yellow] Timestamp (RFC 3161): [yellow]NOT CHECKED[/yellow] — the "
            "bundle carries manifest.dsse.tsr, but no TSA trust anchor was given; its time "
            "is not trusted (pass --tsa-ca-bundle)"
        )
    if pq_check is not None:
        _print_check("Post-quantum signature (ML-DSA-65)", pq_check.ok)
        if not pq_check.ok:
            console.print(f"    [red]✗[/red] {safe(visible(pq_check.detail))}", soft_wrap=True)
    elif pq_unchecked:
        console.print(
            "  [yellow]⚠[/yellow] Post-quantum signature (ML-DSA-65): [yellow]NOT "
            "CHECKED[/yellow] — a .mldsa.json file is beside the bundle, but no key was "
            "given (pass --pq-public-key)",
            soft_wrap=True,
        )
    ok = outcome.ok and tsa_ok and pq_ok
    console.print(
        f"\nartifacts_ok={escape(outcome.digests_ok)}, complete={escape(outcome.complete)}, "
        f"no_extras={escape(outcome.no_extras)}"
    )
    if not ok:
        console.print("[red]Evidence Bundle verification FAILED[/red]")
        raise typer.Exit(code=1)
    if not outcome.members_signed:
        # A legacy bundle: its signed content verified, but not every member is
        # signed. Never reported as a plain PASSED (ADR-0011 Amendment 7).
        console.print(
            "[yellow]Evidence Bundle verification PASSED — signed content only[/yellow] "
            f"({len(outcome.unsigned_members)} member(s) not covered by any signature)"
        )
        return
    if outcome.selection is not None and outcome.selection.partial:
        counts = outcome.selection.counts
        console.print(
            "[yellow]Evidence Bundle verification PASSED — PARTIAL hand-over[/yellow] "
            f"({safe(counts.held)} of {safe(counts.listed)} listed runs; "
            f"{safe(counts.left_out)} left out)"
        )
        return
    console.print("[green]Evidence Bundle verification PASSED[/green]")


def _bundle_refusal(error: str, *, member: str | None = None) -> dict[str, Any]:
    """The ``--json`` object for a bundle that could not be verified at all."""
    return {"kind": "evidence_bundle", "valid": False, "error": error, "member": member}


def _bundle_report(
    outcome: Any, tsa_check: tuple[bool, str, list[str]] | None, *, public_key_given: bool
) -> dict[str, Any]:
    """The ``--json`` object for a verified bundle: the same facts as the text report."""
    signed = outcome.signatures
    tsa_ok = tsa_check is None or tsa_check[0]
    incomplete_fields = (
        {"capture_incomplete": True, "errors": outcome.incomplete_errors()}
        if outcome.incomplete_captures
        else {}
    )
    scope_fields: dict[str, Any] = {}
    if outcome.name_warnings:
        scope_fields["name_warnings"] = list(outcome.name_warnings)
    # Only when the bundle declares it, so other reports are unchanged.
    if outcome.scope_note is not None:
        scope_fields["scope_note"] = outcome.scope_note
    if outcome.selection is not None:
        scope_fields["selection"] = {
            "partial": outcome.selection.partial,
            **outcome.selection.counts.model_dump(),
            "left_out_run_ids": list(outcome.selection.left_out_run_ids),
            "export_statement": outcome.selection.export_statement.model_dump(),
        }
    return {
        **incomplete_fields,
        **scope_fields,
        "kind": "evidence_bundle",
        "valid": bool(outcome.ok and tsa_ok),
        "bundle_id": outcome.manifest.get("bundle_id"),
        "artifacts": outcome.artifact_count,
        "artifacts_ok": outcome.digests_ok,
        "complete": outcome.complete,
        "no_extras": outcome.no_extras,
        "modified": list(outcome.modified),
        "missing": list(outcome.missing),
        "unlisted": list(outcome.unlisted),
        "duplicate_members": list(outcome.duplicate_members),
        "container_problems": list(outcome.container_problems),
        "manifest_hash_ok": signed.manifest_hash_ok,
        "attestations_checked": signed.attestations_checked,
        "bad_signatures": list(signed.bad_signatures),
        "unsigned": list(signed.unsigned),
        "bad_subjects": list(signed.bad_subjects),
        "signature_errors": list(signed.errors),
        "seal_notes": list(signed.seal_notes),
        "members_signed": outcome.members_signed,
        "unsigned_members": list(outcome.unsigned_members),
        "member_problems": list(outcome.member_problems),
        "signer_fingerprints": list(signed.signer_fingerprints),
        "signer_pinned": public_key_given,
        "signer_trusted": not signed.signer_not_trusted if public_key_given else None,
        "timestamp": {
            "present": outcome.has_timestamp_token,
            "chain_checked": tsa_check is not None,
            "chain_ok": tsa_check[0] if tsa_check is not None else None,
        },
    }


def _newer_version_member(path: Path) -> str | None:
    """The first entry that asks for a newer ZIP version than ``zipfile`` reads.

    ``zipfile`` refuses such an archive before it attaches the name, so this reads the
    central directory itself (bounded, no ZIP64). None when it cannot tell.
    """
    import struct

    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 65557))
            tail = handle.read()
            at = tail.rfind(b"PK\x05\x06")
            if at < 0 or len(tail) - at < 22:
                return None
            _disk, _cd_disk, _on_disk, _total, cd_size, cd_offset, _comment = struct.unpack_from(
                "<HHHHIIH", tail, at + 4
            )
            if cd_offset == 0xFFFFFFFF or cd_size > 16 << 20:
                return None
            handle.seek(cd_offset)
            directory = handle.read(cd_size)
    except OSError:
        return None
    pos = 0
    while pos + 46 <= len(directory) and directory[pos : pos + 4] == b"PK\x01\x02":
        flags = struct.unpack_from("<H", directory, pos + 8)[0]
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", directory, pos + 28)
        if directory[pos + 6] > 63:  # zipfile.MAX_EXTRACT_VERSION
            raw = directory[pos + 46 : pos + 46 + name_len]
            return raw.decode("utf-8" if flags & 0x800 else "cp437", errors="replace")
        pos += 46 + name_len + extra_len + comment_len
    return None


#: Left-out runs the text report names; ``--json`` and ``selection.json`` have them all.
_LEFT_OUT_SHOWN = 20


def _print_scope(outcome: Any) -> None:
    """Say when the bundle is a selection, and which listed runs it leaves out."""
    if outcome.scope_note is None:
        return
    console.print(f"  [yellow]![/yellow] {_archive_text(outcome.scope_note)}", soft_wrap=True)
    if outcome.selection is None:
        return
    said = outcome.selection.export_statement
    console.print(
        f"    exported by: {_archive_text(said.exported_by or 'not stated')}; "
        f"authority: {_archive_text(said.authority or 'not stated')} ({_archive_text(said.basis)})",
        soft_wrap=True,
    )
    left_out = outcome.selection.left_out_run_ids
    for run_id in left_out[:_LEFT_OUT_SHOWN]:
        console.print(f"    left out: {_archive_text(run_id)}", soft_wrap=True)
    if len(left_out) > _LEFT_OUT_SHOWN:
        console.print(
            f"    … and {safe(len(left_out) - _LEFT_OUT_SHOWN)} more "
            "(selection.json names them all)"
        )


def _print_members(outcome: Any) -> None:
    """Report the members statement check (ADR-0011 Amendment 7, review r8)."""
    if outcome.member_problems:
        _print_check("Every bundle member is covered by the signed members statement", False)
        for problem in outcome.member_problems:
            console.print(f"    [red]✗ members:[/red] {_archive_text(problem)}")
        return
    if outcome.members_signed:
        _print_check("Every bundle member is covered by the signed members statement", True)
        return
    unsigned = outcome.unsigned_members
    shown = ", ".join(unsigned[:8]) + (f", … (+{len(unsigned) - 8})" if len(unsigned) > 8 else "")
    console.print(
        "  [yellow]![/yellow] signed content only: this bundle has no members statement "
        "(exported before it existed), so these members are not covered by any signature "
        f"and are not verified: {_archive_text(shown)}"
    )


def _bundle_tsa_check(
    zf: Any,
    names: set[str],
    tsa_ca_bundle: Path,
    *,
    crl_dir: Path | None,
    crl_strict: bool,
) -> tuple[bool, str, list[str]]:
    """TSA trust-chain check for an Evidence Bundle ZIP's ``manifest.dsse.tsr``.

    The token timestamps ``attestations/run.intoto.json`` (ADR-0030), so its
    message imprint must equal that entry's SHA-256. Reads are size-bounded.
    """
    from novafabric.evidence.bundle_verify import (  # noqa: PLC0415
        MEMBER_READ_ERRORS,
        open_member,
    )
    from novafabric.trust.novaseal.tsa_token import MAX_TOKEN_BYTES  # noqa: PLC0415

    if "manifest.dsse.tsr" not in names:
        return _tsa_chain_check(None, b"", [tsa_ca_bundle])
    if "attestations/run.intoto.json" not in names:
        return False, "bundle has a timestamp token but no attestations/run.intoto.json", []
    digest = hashlib.sha256()
    try:
        with open_member(zf, "manifest.dsse.tsr") as handle:
            token = handle.read(MAX_TOKEN_BYTES + 1)
        with open_member(zf, "attestations/run.intoto.json") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except MEMBER_READ_ERRORS as exc:
        return False, f"timestamp input is unreadable: {type(exc).__name__}", []
    return _tsa_chain_check(
        token, digest.digest(), [tsa_ca_bundle], crl_dir=crl_dir, crl_strict=crl_strict
    )


def _verify_redaction_seal(
    seal_path: Path,
    report_path: Path | None = None,
    *,
    ca_bundle: Path | None = None,
    crl_dir: Path | None = None,
    crl_strict: bool = False,
) -> None:
    """Verify a ``nova subject-proof`` report seal (G-CROSS-004) against its report.

    Three checks, all required (review cli-b-02): the envelope's signature verifies;
    its signed payload is exactly *report_path* bound to intent ``authored`` — the
    form ``nova subject-proof`` seals — or ``verified``, which earlier releases
    wrote, so a valid seal over some other document does not pass; and the signer's
    identity is reported: ``SELF-ASSERTED`` without
    *ca_bundle* (any self-made key signs a valid envelope), chain-validated — or
    failed — with it. *report_path* defaults to ``X.json`` for ``X.seal.json``.

    Exits 0 when every check passes, 1 when one fails, 2 when *report_path* is a
    directory or does not exist (a capsule is not what this seal covers).
    """
    if not seal_path.exists():
        console.print(f"[red]Error:[/red] seal file not found: {safe(seal_path)}")
        raise typer.Exit(code=1)
    if report_path is None:
        report_path = seal_path.with_name(seal_path.name.removesuffix(".seal.json") + ".json")
    if not report_path.is_file():
        what = "is a directory" if report_path.is_dir() else "does not exist"
        err_console.print(
            f"[red]Error:[/red] {safe(report_path)} {safe(what)}. With --check-redaction, pass the "
            "report JSON the seal covers (proof.json for proof.seal.json), not a capsule."
        )
        raise typer.Exit(code=2)

    console.print(f"\n[bold]Redaction proof seal:[/bold] {escape(seal_path.name)}")
    try:
        from novafabric.trust.novaseal.envelope import (
            EnvelopeError,
            SigningIntent,
            bind_intent,
            extract_payload,
            verify_envelope,
        )

        seal_bytes = seal_path.read_bytes()
        verify_envelope(seal_bytes)
    except Exception as exc:
        _print_check("Signature (DSSE ECDSA P-256)", False)
        console.print(f"\n[red]✗[/red] {safe(exc)}")
        console.print("\n[red]Redaction proof seal is INVALID[/red]")
        raise typer.Exit(code=1) from exc
    _print_check("Signature (DSSE ECDSA P-256)", True)

    signed_as: str | None = None
    try:
        payload = extract_payload(seal_bytes)
        report = json.loads(report_path.read_bytes())
        for intent in (SigningIntent.AUTHORED, SigningIntent.VERIFIED):
            expected = json.dumps(
                bind_intent(report, intent), sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            if payload == expected:
                signed_as = intent.value
                break
    except (OSError, ValueError, TypeError, AttributeError, EnvelopeError):
        signed_as = None
    covered = signed_as is not None
    _print_check(
        f"Seal covers the report {report_path.name} (intent: {signed_as or 'authored'})",
        covered,
    )
    if not covered:
        console.print(
            f"\n[red]✗[/red] the signed payload does not cover {safe(report_path)}: the report "
            "was edited, or the seal belongs to another document or intent"
        )
        console.print("\n[red]Redaction proof seal is INVALID[/red]")
        raise typer.Exit(code=1)

    if ca_bundle is None:
        console.print(
            "  Signer: [yellow]SELF-ASSERTED[/yellow] — any key signs a valid envelope; "
            "pass --ca-bundle to validate the signer chain"
        )
    else:
        from novafabric.trust.novaseal.capsule_verify import signer_chain_check

        chain = signer_chain_check(
            seal_bytes, ca_bundle, crl_dir=crl_dir, crl_strict=crl_strict
        )
        _print_check(f"Signer chain ({ca_bundle.name})", chain.ok)
        if not chain.ok:
            console.print(f"\n[red]✗[/red] {safe(chain.reason)}")
            console.print("\n[red]Redaction proof seal is INVALID[/red]")
            raise typer.Exit(code=1)
        console.print(f"    {safe(chain.reason)}")
    console.print("\n[green]Redaction proof seal is VALID[/green]")
