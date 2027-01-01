from __future__ import annotations

import hashlib
import json
import logging
import os
import shlex
import zipfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Optional  # noqa: UP007

import typer
import yaml
from rich.console import Console

from novafabric import _bounded_yaml
from novafabric import _paths as _nf_paths
from novafabric._bounded_read import read_regular_text
from novafabric._safe_path import publish_text, replacing_file
from novafabric.cli._capsule_check import (
    echo_components_left_out,
    echo_skipped_lines,
    require_readable_capsule,
)
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._sealed_output import (
    refuse_chosen_output,
    refuse_default_output,
)
from novafabric.evidence.bundle import (
    CapsuleValidationError,
    EvidenceBundleBuilder,
    PolicyAuditUnavailableError,
    UnsafeSkipsError,
    UnusableProofError,
    reseal_bundle_members,
)
from novafabric.evidence.pq_signature import (
    PqSignatureError,
    PqSigner,
    sidecar_path,
    sign_bundle,
)
from novafabric.evidence.signing import LocalSigner
from novafabric.policy import PolicyDeniedError
from novafabric.proxy._url import redacted_url
from novafabric.trust._rfc3161 import DEFAULT_TSA_URL, TimestampError, add_rfc3161_timestamp

console = Console(emoji=False)
logger = logging.getLogger(__name__)

# Environment variable name for TSA URL
_ENV_TSA_URL = "NOVAFABRIC_TSA_URL"
# Config file location
_CONFIG_FILE = _nf_paths.nova_home() / "config.yaml"
#: Values ``--custodian-provenance`` accepts: the ``Custodian.provenance`` literal
#: in :mod:`novafabric.evidence.admissibility` (a test pins the two together).
CUSTODIAN_PROVENANCES = ("novaseal-identity", "oidc", "operator_declared")

TIMESTAMP_VERIFIER_SECTION = """\
## Timestamp (RFC 3161)

This bundle includes a trusted timestamp from a Timestamp Authority (TSA).
The raw DER-encoded TimeStampResponse is stored as `manifest.dsse.tsr`.
It timestamps the bytes of `attestations/run.intoto.json`, which adding it does
not change. The token is listed in `manifest.json` `artifacts[]` (and pinned by
`manifest_dsse_tsr_sha256`), and the digest recorded for this README includes
this section, so steps 1-2 of the recipe above cover both files.

To verify the timestamp independently (requires OpenSSL 1.1+):

```bash
# Extract the DSSE envelope and TSR from the bundle
unzip evidence.zip attestations/run.intoto.json manifest.dsse.tsr -d bundle/

# Verify the TSR covers the DSSE envelope bytes
openssl ts -verify -in bundle/manifest.dsse.tsr -data bundle/attestations/run.intoto.json \\
  -CAfile tsa-ca-bundle.crt
```

FreeTSA root certificate: https://freetsa.org/files/tsa.crt
For production EU-regulated deployments, configure a QTSP TSA (eIDAS Art. 41(2)).
For US-regulated deployments, any commercially operated RFC 3161 TSA satisfies
SEC 17a-4(f) "reliable timestamp" requirements.
"""


class TsaConfigError(ValueError):
    """``config.yaml`` exists but its ``evidence.tsa_url`` cannot be read."""


def _config_tsa_url() -> str | None:
    """``evidence.tsa_url`` from ``$NOVAFABRIC_HOME/config.yaml``; None when not set.

    A file that is present but unreadable, not YAML, or the wrong shape raises
    :class:`TsaConfigError`. It used to be skipped without a word, so a typo in
    the file sent the timestamp request to the env var's TSA or the public
    default instead of the TSA the operator configured.
    """
    if not _CONFIG_FILE.exists():
        return None
    try:
        config = _bounded_yaml.safe_load(read_regular_text(_CONFIG_FILE, encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise TsaConfigError(f"cannot read {_CONFIG_FILE}: {exc}") from exc
    except yaml.YAMLError as exc:
        # The parser's own words quote the line, which may be the TSA URL and its password.
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise TsaConfigError(
            f"cannot read {_CONFIG_FILE}: not valid YAML{where} ({type(exc).__name__})"
        ) from None
    if config is None:
        return None
    if not isinstance(config, dict):
        raise TsaConfigError(f"{_CONFIG_FILE} is not a YAML mapping")
    evidence = config.get("evidence")
    if evidence is None:
        return None
    if not isinstance(evidence, dict):
        raise TsaConfigError(f"'evidence' in {_CONFIG_FILE} is not a mapping")
    tsa_url = evidence.get("tsa_url")
    if tsa_url is None:
        return None
    if not isinstance(tsa_url, str) or not tsa_url.strip():
        raise TsaConfigError(f"'evidence.tsa_url' in {_CONFIG_FILE} is not a non-empty string")
    return tsa_url


def _resolve_tsa_url(cli_url: Optional[str]) -> str:  # noqa: UP007
    """Resolve TSA URL using precedence: CLI arg > config file > env var > default.

    Raises:
        TsaConfigError: no CLI URL was given and the config file is present but
            cannot be read (see :func:`_config_tsa_url`).
    """
    if cli_url:
        return cli_url
    tsa_url = _config_tsa_url()
    if tsa_url is not None:
        return tsa_url
    # Environment variable
    env_url = os.environ.get(_ENV_TSA_URL)
    if env_url:
        return env_url
    return DEFAULT_TSA_URL


def _sha256_hex(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


#: RFC 3161 §4 media type of a TimeStampResp (``manifest.dsse.tsr``).
TSR_MEDIA_TYPE = "application/timestamp-reply"


def _record_artifact(
    manifest: dict[str, Any], path: str, data: bytes, media_type: str
) -> None:
    """Set (or add) *path*'s ``artifacts[]`` entry to the digest and size of *data*.

    Keeps ``artifacts[]`` sorted by path, the order the builder writes it in, and
    preserves any existing ``covered_by``.
    """
    artifacts: list[dict[str, Any]] = manifest.setdefault("artifacts", [])
    entry = next((a for a in artifacts if a.get("path") == path), None)
    if entry is None:
        entry = {"path": path, "media_type": media_type}
        artifacts.append(entry)
        artifacts.sort(key=lambda a: str(a.get("path", "")))
    entry["size_bytes"] = len(data)
    entry["sha256"] = _sha256_hex(data)


def _dsse_path(bundle: Path) -> Path:
    return Path(str(bundle) + ".dsse.json")


def _write_entry(zf_out: zipfile.ZipFile, item: zipfile.ZipInfo, data: bytes) -> None:
    """Write *data* as *item*, without the ZIP64 field and version of its old place.

    ``writestr`` adds its own where the new archive needs them; a copied field would be
    a second statement, which verification refuses.
    """
    item.extra = b""
    item.extract_version = item.create_version = zipfile.DEFAULT_VERSION
    zf_out.writestr(item, data)


def _rewrite_zip_entry(bundle_path: Path, entry_name: str, new_data: bytes) -> None:
    """Replace a single file entry in a ZIP archive (atomic via temp file)."""
    with (
        replacing_file(bundle_path) as out,
        zipfile.ZipFile(bundle_path, "r") as zf_in,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf_out,
    ):
        for item in zf_in.infolist():
            if item.filename == entry_name:
                _write_entry(zf_out, item, new_data)
            else:
                _write_entry(zf_out, item, zf_in.read(item.filename))


@contextmanager
def _staging_folder() -> Iterator[Path | None]:
    """The server exports' staging folder, or ``None`` when it cannot be used.

    The evidence folder need not be where this command writes, so one that is read-only
    or belongs to another user does not stop the export: the copy then goes to the
    system's temporary folder, and the command says so.
    """
    from novafabric.capsule._manifest_write import ManifestWriteError  # noqa: PLC0415
    from novafabric.evidence.workspace import export_workspace  # noqa: PLC0415

    folder = _nf_paths.evidence_dir()
    with ExitStack() as stack:
        work: Path | None = None
        try:
            work = stack.enter_context(export_workspace(folder))
        except (OSError, ManifestWriteError) as exc:
            typer.echo(
                f"note: the evidence folder {folder} cannot be used for staging ({exc}); "
                "using the system's temporary folder, where a killed export leaves its copy.",
                err=True,
            )
        yield work


def _add_timestamp_to_bundle(
    bundle_path: Path,
    tsa_url: str,
    timestamp_optional: bool,
    *,
    signer: LocalSigner | None = None,
) -> None:
    """Post-process an Evidence Bundle ZIP to add an RFC 3161 timestamp.

    Steps (per ADR-0030):
    1. Read the primary DSSE envelope (attestations/run.intoto.json) bytes.
    2. Call the TSA to get a TSR DER.
    3. Write the TSR as `manifest.dsse.tsr` into the ZIP.
    4. Append OpenSSL verification instructions to README.md inside the ZIP.
    5. Rewrite manifest.json: re-record README.md's digest and size, list
       manifest.dsse.tsr in artifacts[], add manifest_dsse_tsr_sha256,
       timestamp_status, timestamp_tsa_url, and recompute manifest_hash — so
       every file is still covered by the bundle's own verification recipe.
    6. With *signer* (the key that built the bundle), re-sign the members statement
       (ADR-0011 Amendment 7) so it covers the new README, the token and the new
       manifest fields; without it a bundle that carries one no longer verifies.
    """
    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = zf.namelist()
        dsse_path = "attestations/run.intoto.json"
        if dsse_path not in names:
            console.print(
                "[red]✗[/red] cannot find attestations/run.intoto.json in bundle "
                "— skipping timestamp"
            )
            return
        dsse_bytes = zf.read(dsse_path)
        manifest_json = zf.read("manifest.json")
        readme_bytes = zf.read("README.md") if "README.md" in names else b""

    # Request TSR from TSA
    try:
        tsr_der = add_rfc3161_timestamp(dsse_bytes, tsa_url)
    except TimestampError as exc:
        if timestamp_optional:
            logger.warning("timestamp skipped (--timestamp-optional): %s", exc)
            console.print(
                f"[yellow]⚠[/yellow] RFC 3161 timestamp skipped "
                f"(--timestamp-optional): {escape(exc)}"
            )
            # Record failure in manifest.json and recompute manifest_hash
            manifest = json.loads(manifest_json)
            manifest["timestamp_status"] = "failed"
            manifest["timestamp_failure_reason"] = str(exc)
            work = {k: v for k, v in manifest.items() if k != "manifest_hash"}
            canonical = json.dumps(work, sort_keys=True, separators=(",", ":"))
            manifest["manifest_hash"] = _sha256_hex(canonical.encode())
            _rewrite_zip_entry(
                bundle_path,
                "manifest.json",
                json.dumps(manifest, indent=2, sort_keys=True).encode(),
            )
            if signer is not None:
                reseal_bundle_members(bundle_path, signer)
            return
        raise

    tsr_sha256 = _sha256_hex(tsr_der)

    # Build updated README FIRST: its digest must be the one manifest.json records.
    new_readme_bytes = readme_bytes
    if new_readme_bytes and not new_readme_bytes.endswith(b"\n"):
        new_readme_bytes += b"\n"
    new_readme_bytes += b"\n" + TIMESTAMP_VERIFIER_SECTION.encode()

    # Update manifest.json. Every file this step changes or adds is re-recorded in
    # artifacts[] before manifest_hash is recomputed, so the bundle's own recipe
    # (step 2: recompute every artifact's SHA-256) and `nova verify`'s
    # no-unlisted-files check both still pass. Neither README.md nor the token is
    # inside any signed statement — the token timestamps the unchanged
    # attestations/run.intoto.json — so re-recording them changes no signature.
    manifest = json.loads(manifest_json)
    _record_artifact(manifest, "README.md", new_readme_bytes, "text/markdown")
    _record_artifact(manifest, "manifest.dsse.tsr", tsr_der, TSR_MEDIA_TYPE)
    manifest["manifest_dsse_tsr_sha256"] = tsr_sha256
    manifest["timestamp_status"] = "ok"
    # The bundle is handed to third parties; the request above used the URL as given.
    manifest["timestamp_tsa_url"] = redacted_url(tsa_url)
    work = {k: v for k, v in manifest.items() if k != "manifest_hash"}
    canonical = json.dumps(work, sort_keys=True, separators=(",", ":"))
    manifest["manifest_hash"] = _sha256_hex(canonical.encode())
    new_manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode()

    # Rewrite bundle atomically
    with (
        replacing_file(bundle_path) as out,
        zipfile.ZipFile(bundle_path, "r") as zf_in,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf_out,
    ):
        for item in zf_in.infolist():
            if item.filename == "manifest.json":
                _write_entry(zf_out, item, new_manifest_bytes)
            elif item.filename == "README.md":
                _write_entry(zf_out, item, new_readme_bytes)
            else:
                _write_entry(zf_out, item, zf_in.read(item.filename))
        # Add the TSR as a new entry
        zf_out.writestr("manifest.dsse.tsr", tsr_der)
    if signer is not None:
        reseal_bundle_members(bundle_path, signer)


def export_evidence_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        "-o",
        help="Path to the evidence bundle ZIP to write.",
    ),
    key: Path | None = typer.Option(
        None,
        "--key",
        exists=True,
        dir_okay=False,
        readable=True,
        help="Path to a PEM-encoded ed25519 private key for local-key signing.",
    ),
    sigstore: bool = typer.Option(
        False,
        "--sigstore",
        help=(
            "Publish the bundle's DSSE envelope to a Rekor transparency log. "
            "Requires NOVA_REKOR_URL; skipped with a warning if unset. Note: "
            "this is transparency-log publication, not Sigstore keyless "
            "signing — the bundle is still signed by the configured key."
        ),
    ),
    allow_unsafe_skips: bool = typer.Option(
        False,
        "--allow-unsafe-skips",
        help="Permit export when redaction-proof.json contains unsafe_skips entries.",
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help=(
            "A seal that exists must cover everything. "
            "Refuse (exit 1, no file written) a capsule holding any file its seal does "
            "not cover: added after sealing, or sealed before per-file digests. Without "
            "it, added files are left out and listed, and the older seal is recorded."
        ),
    ),
    include_derived: bool = typer.Option(
        False,
        "--include-derived",
        help=(
            "Carry the post-seal files c2pa-manifest.json, aibom.json and "
            "system-card.intoto.json under derived/ in the bundle. They are listed as not "
            "covered by the seal. Each is secret-scanned first; a finding refuses the export. "
            "Without this flag they are left out, as before."
        ),
    ),
    require_seal: bool = typer.Option(
        False,
        "--require-seal",
        help=(
            "There must be a seal. "
            "Refuse (exit 2, no file written) a capsule that carries no .seal. By default "
            "an unsealed capsule still exports, and so does one whose .seal was deleted unless "
            "the NovaSeal log records its run. A seal that fails verification or was removed "
            "that way is always refused. This does not make `nova verify` check "
            "the seal inside the bundle."
        ),
    ),
    timestamp: bool = typer.Option(
        False,
        "--timestamp/--no-timestamp",
        help=(
            "Request an RFC 3161 trusted timestamp from a TSA after assembling "
            "the DSSE envelope (ADR-0030). The TSR is stored as manifest.dsse.tsr "
            "inside the bundle."
        ),
    ),
    timestamp_url: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--timestamp-url",
        help=(
            "TSA URL to use for RFC 3161 timestamping. Overrides "
            f"~/.novafabric/config.yaml evidence.tsa_url, {_ENV_TSA_URL} env var, "
            f"and the default ({DEFAULT_TSA_URL})."
        ),
    ),
    timestamp_optional: bool = typer.Option(
        False,
        "--timestamp-optional",
        help=(
            "If the TSA is unreachable or rejects the request, log a warning and "
            "continue rather than failing. The failure reason is recorded in "
            "manifest.json under 'timestamp_failure_reason'."
        ),
    ),
    with_custody: bool = typer.Option(
        False,
        "--with-custody",
        help=(
            "Embed an FRE-902(14) court-admissibility block (chain-of-custody + "
            "self-authentication; technical material only, a court decides "
            "admissibility) in the manifest, built from the audit log + "
            "capsule hash (ADR-0095). Unwitnessed fields are marked operator_declared."
        ),
    ),
    custodian: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--custodian",
        help="Custodian identity for --with-custody (e.g. email). Omit → operator_declared.",
    ),
    custodian_provenance: str = typer.Option(
        "operator_declared",
        "--custodian-provenance",
        help="novaseal-identity | oidc | operator_declared (for --with-custody).",
    ),
    dsse: bool = typer.Option(
        False,
        "--dsse",
        help=(
            "Also emit a standard DSSE outer envelope wrapping the bundle manifest "
            "(<bundle>.dsse.json, payloadType application/vnd.novafabric.bundle+json, "
            "NF-029/ADR-0096). Verifiable with `nova verify-envelope` or stock cosign. "
            "Opt-in: without this flag the bundle output is byte-for-byte unchanged."
        ),
    ),
    pq_key: Path | None = typer.Option(
        None,
        "--pq-key",
        exists=True,
        dir_okay=False,
        readable=True,
        help=(
            "Experimental. PEM ML-DSA-65 private key: also write <bundle>.mldsa.json, a "
            "post-quantum signature over the finished ZIP. The ed25519 signatures and "
            "the ZIP itself are unchanged. Check it with `nova verify --pq-public-key`."
        ),
    ),
) -> None:
    """Build a signed Evidence Bundle ZIP from a capsule.

    The ZIP holds a copy of the whole capsule (run-capsule/), its lineage
    edges, the JSON schemas, in-toto DSSE attestations signed with a local
    Ed25519 key, and a manifest.json with a SHA-256 for every file plus the
    verification recipe (full list: docs/architecture/sealing-and-verification.md).

    A capsule holding a symbolic link is refused (exit 1): the export never
    follows a link, whose target could be any file you can read.

    Scope: single capsule.

    \b
    Examples:
      # --key is the Ed25519 key `nova init` wrote; --output is required
      nova export-evidence path/to/my-capsule/ --key ~/.novafabric/keys/signing_key.pem \\
          --output bundle.zip
    """
    # Checked first: an unknown value used to reach the Custodian model and end
    # in a pydantic traceback after the signing key was loaded.
    if custodian_provenance not in CUSTODIAN_PROVENANCES:
        raise typer.BadParameter(
            f"{custodian_provenance!r} is not one of: {', '.join(CUSTODIAN_PROVENANCES)}",
            param_hint="'--custodian-provenance'",
        )
    # Written beside --output, which is all that the check of every command looks at.
    if dsse:
        refuse_chosen_output(_dsse_path(output))
    if pq_key is not None:
        refuse_chosen_output(sidecar_path(output))
    if key is None:
        # L5: `nova init` is the command that writes the evidence-signing key.
        default_key = _nf_paths.local_key_path()
        console.print(
            "[red]✗[/red] --key is required (local Ed25519 signing). Run `nova init` "
            "to generate one, then pass "
            f"--key {escape(shlex.quote(str(default_key)))}",
            soft_wrap=True,
            markup=True,
            highlight=False,
        )
        raise typer.Exit(code=1)

    try:
        signer = LocalSigner(key)
    except Exception as exc:
        console.print(f"[red]✗[/red] failed to load signing key: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    # Loaded before anything is written, so a key that cannot sign leaves no bundle.
    pq_signer: PqSigner | None = None
    if pq_key is not None:
        try:
            pq_signer = PqSigner(pq_key)
        except (PqSignatureError, OSError) as exc:
            console.print(
                f"[red]✗[/red] --pq-key: {escape(str(exc))} — no bundle written.",
                soft_wrap=True,
                highlight=False,
            )
            raise typer.Exit(code=1) from exc

    # Resolved before anything is written: a config.yaml that cannot be read stops
    # the export instead of timestamping with a TSA the operator did not choose.
    tsa_url: str | None = None
    if timestamp:
        try:
            tsa_url = _resolve_tsa_url(timestamp_url)
        except TsaConfigError as exc:
            console.print(
                f"[red]✗[/red] {escape(str(exc))} — no bundle written. Fix the file, or "
                "name the TSA with --timestamp-url.",
                soft_wrap=True,
                highlight=False,
            )
            raise typer.Exit(code=1) from exc

    custody_arg = None
    if with_custody and custodian:
        from novafabric.evidence.admissibility import Custodian

        custody_arg = Custodian(
            identity=custodian,
            provenance=custodian_provenance,  # type: ignore[arg-type]
        )
    from novafabric.compliance.export._seal_guard import (
        CapsuleSealInvalidError,
        StrictCoverageError,
        refuse_uncovered,
    )

    try:
        if strict:
            refuse_uncovered(capsule_dir)
        with _staging_folder() as work:
            builder = EvidenceBundleBuilder(
                capsule_dir=capsule_dir,
                signer=signer,
                output_path=output,
                allow_unsafe_skips=allow_unsafe_skips,
                require_seal=require_seal,
                with_custody=with_custody,
                custodian=custody_arg,
                include_derived=include_derived,
                workspace=work,
            )
            out_path = builder.build()
    except CapsuleSealInvalidError as exc:
        # As the compliance exporters do: exit 2, no file written.
        raise typer.BadParameter(str(exc)) from exc
    except StrictCoverageError as exc:
        console.print(f"[red]✗[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    except UnsafeSkipsError as exc:
        console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=2) from exc
    except PolicyDeniedError as exc:
        console.print(f"[red]✗[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    except UnusableProofError as exc:
        console.print(f"[red]✗[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=2) from exc
    except (CapsuleValidationError, PolicyAuditUnavailableError) as exc:
        console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc

    if tsa_url is not None:
        shown = redacted_url(tsa_url)  # it may hold a password
        console.print(f"[dim]Requesting RFC 3161 timestamp from {escape(shown)} …[/dim]")
        try:
            _add_timestamp_to_bundle(out_path, tsa_url, timestamp_optional, signer=signer)
        except TimestampError as exc:
            console.print(f"[red]✗[/red] RFC 3161 timestamp failed: {escape(exc)}")
            raise typer.Exit(code=1) from exc

    if sigstore:
        try:
            with zipfile.ZipFile(out_path) as _zf:
                _envelope_bytes = _zf.read("attestations/run.intoto.json")
        except (KeyError, zipfile.BadZipFile) as _exc:
            console.print(
                f"[yellow]⚠[/yellow] could not extract DSSE envelope for Rekor: {escape(_exc)}"
            )
        else:
            from novafabric.promote.rekor_client import (  # noqa: PLC0415
                maybe_publish,
                publish_refusal,
            )

            _log_uuid = maybe_publish(_envelope_bytes)
            if _log_uuid:
                console.print(
                    f"[green]✓[/green] Rekor transparency log entry: {escape(_log_uuid)}"
                )
            elif refusal := publish_refusal():
                console.print(f"[yellow]⚠[/yellow] Rekor publish refused: {safe(refusal)}")
            else:
                console.print(
                    "[yellow]⚠[/yellow] Rekor publish skipped "
                    "(set NOVA_REKOR_URL to enable)"
                )

    if dsse:
        from novafabric.envelopes.dsse import wrap_bundle  # noqa: PLC0415

        try:
            with zipfile.ZipFile(out_path) as _zf:
                manifest_bytes = _zf.read("manifest.json")
        except (KeyError, zipfile.BadZipFile) as exc:
            console.print(f"[red]✗[/red] could not read manifest for DSSE wrap: {escape(exc)}")
            raise typer.Exit(code=1) from exc
        envelope = wrap_bundle(manifest_bytes, signer)
        dsse_path = _dsse_path(out_path)
        publish_text(dsse_path, json.dumps(envelope, indent=2), chosen=False)
        console.print(f"[green]✓[/green] DSSE envelope written: {escape(dsse_path)}")

    # Last: every step above that rewrites the ZIP would invalidate it.
    if pq_signer is not None:
        try:
            pq_path = sign_bundle(out_path, pq_signer)
        except OSError as exc:
            console.print(
                f"[red]✗[/red] bundle written, but NOT signed with ML-DSA: {escape(str(exc))}",
                soft_wrap=True,
            )
            raise typer.Exit(code=1) from exc
        console.print(f"[green]✓[/green] ML-DSA-65 signature written: {escape(str(pq_path))}")

    console.print(
        f"[green]✓[/green] evidence bundle written: {escape(out_path)} "
        f"({escape(out_path.stat().st_size)} bytes)"
    )
    for note in builder.seal_notes:
        console.print(f"[yellow]![/yellow] {escape(note)}", soft_wrap=True)


# ---------------------------------------------------------------------------
# cap-002: EU AI Act Annex IV export
# ---------------------------------------------------------------------------


def export_annex_iv_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    output_dir: Path = typer.Option(
        ...,
        "--output-dir",
        "-o",
        help="Directory to write annex-iv-<deployment_id>.jsonld (and optionally .pdf).",
    ),
    deployment_id: str = typer.Option(
        ...,
        "--deployment-id",
        help="Operator-assigned deployment identifier for the Annex IV document.",
    ),
    pdf: bool = typer.Option(
        False,
        "--pdf/--no-pdf",
        help=(
            "Also render a PDF using WeasyPrint (BSD-2-Clause). "
            r"Requires: pip install 'novafabric\[compliance]'"
        ),
    ),
) -> None:
    """Export EU AI Act Annex IV technical documentation from a capsule.

    Annex IV requires providers of high-risk AI systems to maintain
    technical documentation demonstrating compliance with Regulation
    EU 2024/1689. The export fills NovaFabric's own checklist of 15 elements
    for the 9 points of Annex IV; it does not show that they are met.

    Scope: single capsule.

    \b
    Examples:
      nova export-annex-iv path/to/my-capsule/ --output-dir ./compliance \\
        --deployment-id prod-v1
    """
    try:
        from novafabric.compliance.export.annex_iv import AnnexIVExporter
        from novafabric.compliance.export.models import ANNEX_IV_CHECKLIST_NOTE
        from novafabric.compliance.export.renderer import DocumentRenderer
    except ImportError as exc:
        console.print(
            f"[red]✗[/red] compliance module not available: {escape(exc)}. "
            "Ensure novafabric is installed with the compliance extra."
        )
        raise typer.Exit(code=1) from exc

    try:
        exporter = AnnexIVExporter()
        document = exporter.build_annex_iv_document(
            deployment_id=deployment_id,
            capsule_dir=capsule_dir,
        )
    except Exception as exc:
        console.print(f"[red]✗[/red] Annex IV export failed: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    renderer = DocumentRenderer()
    try:
        json_ld_path, pdf_path = renderer.render(document, output_dir, pdf=pdf)
    except ImportError as exc:
        console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc
    except Exception as exc:
        console.print(f"[red]✗[/red] Render failed: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    complete = sum(
        1 for e in document.elements if e.completeness_flag == "complete"
    )
    console.print(
        f"[green]✓[/green] Annex IV document written: {escape(json_ld_path)} "
        f"({escape(complete)} of {len(document.elements)} checklist elements complete)"
    )
    console.print(ANNEX_IV_CHECKLIST_NOTE, soft_wrap=True, markup=False)
    if pdf_path:
        console.print(f"[green]✓[/green] PDF written: {escape(pdf_path)}")


# ---------------------------------------------------------------------------
# cap-005: NIS2 incident report export
# ---------------------------------------------------------------------------


def export_nis2_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to the incident Run Capsule directory.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        "-o",
        help="Path to write the NIS2 incident report JSON file.",
    ),
    incident_id: str = typer.Option(
        ...,
        "--incident-id",
        help="Operator-assigned incident identifier.",
    ),
    phase: int = typer.Option(
        1,
        "--phase",
        min=1,
        max=3,
        help="NIS2 reporting phase: 1 (initial, ≤24h) | 2 (detailed, ≤72h) | 3 (final, ≤1 month).",
    ),
    detected_at: str | None = typer.Option(
        None,
        "--detected-at",
        help=(
            "When the incident was first detected: ISO 8601 with a UTC offset, such as "
            "2026-06-12T10:00:00+02:00. Without it first_detection_timestamp is missing."
        ),
    ),
) -> None:
    """Export a NIS2 incident report from a capsule.

    Generates a structured incident report per NIS2 Directive (EU 2022/2555,
    Art. 23). Use when reporting a cybersecurity incident involving an AI
    system to the relevant national authority.

    Scope: single capsule.

    \b
    Examples:
      nova export-nis2 path/to/my-capsule/ --output incident.json \\
        --incident-id INC-001 --detected-at 2026-06-12T08:00:00Z
    """
    try:
        from novafabric.compliance.export.nis2 import NIS2Exporter, parse_detected_at
    except ImportError as exc:
        console.print(
            f"[red]✗[/red] compliance module not available: {escape(exc)}"
        )
        raise typer.Exit(code=1) from exc

    operator_inputs: dict[str, str] = {}
    if detected_at is not None:
        try:
            parse_detected_at(detected_at)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--detected-at") from exc
        operator_inputs["first_detection_timestamp"] = detected_at

    require_readable_capsule(capsule_dir, "nova export-nis2", seal_checked=True)
    exporter = NIS2Exporter(cap006_available=False)
    try:
        report = exporter.build_nis2_report(
            incident_id=incident_id,
            capsule_dir=capsule_dir,
            phase=phase,
            operator_inputs=operator_inputs,
        )
    except Exception as exc:
        console.print(f"[red]✗[/red] NIS2 export failed: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    missing = sum(
        1 for e in report.completeness_summary if e.status == "missing"
    )
    console.print(
        f"[green]✓[/green] NIS2 Phase {escape(phase)} report written: {escape(output)} "
        f"({escape(missing)} fields missing/blocked)"
    )


# ---------------------------------------------------------------------------
# cap-007: GDPR Art.30 Records of Processing Activities export
# ---------------------------------------------------------------------------


def export_ropa_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        "-o",
        help="Path to write the RoPA JSON-LD file.",
    ),
    controller_name: str = typer.Option(
        "",
        "--controller-name",
        help="GDPR Art.30(1)(a) — name of the data controller.",
    ),
    controller_contact: str = typer.Option(
        "",
        "--controller-contact",
        help="GDPR Art.30(1)(a) — contact details of the data controller.",
    ),
) -> None:
    """Export a GDPR Art.30 Records of Processing Activities entry from a capsule.

    Generates a draft RoPA entry from the data processing recorded in one run,
    for the record GDPR Article 30 requires. Review and complete it: it is not
    by itself a complete Article 30 record.

    Scope: single capsule.

    \b
    Examples:
      nova export-ropa path/to/my-capsule/ --output ropa.json
    """
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
    from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter

    cfg: dict[str, str] = {}
    if controller_name:
        cfg["controller_name"] = controller_name
    if controller_contact:
        cfg["controller_contact"] = controller_contact

    require_readable_capsule(capsule_dir, "nova export-ropa", seal_checked=True)
    exporter = GDPRRoPAExporter(operator_config=cfg)
    try:
        entry = exporter.build_ropa_entry(capsule_dir)
    except CapsuleSealInvalidError as exc:
        # A seal that exists but fails is evidence of tampering: exit 2, no file written.
        raise typer.BadParameter(str(exc)) from exc
    except Exception as exc:
        console.print(f"[red]✗[/red] RoPA export failed: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    from novafabric.compliance.export.gdpr_ropa import RoPADocument
    doc = RoPADocument(
        controller_name=entry.controller_name,
        entries=[entry],
        total_entries=1,
        completeness_summary={entry.completeness: 1},
    )
    out_path = exporter.export_json(doc, output)
    console.print(
        f"[green]✓[/green] GDPR RoPA written: {escape(out_path)} "
        f"(completeness={escape(entry.completeness)}, missing={escape(entry.missing_fields)})"
    )


# ---------------------------------------------------------------------------
# cap-008: AI-SBOM / CycloneDX ML-BOM export
# ---------------------------------------------------------------------------


def export_aibom_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    output: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--output",
        "-o",
        help="Path to write the CycloneDX 1.7 ML-BOM JSON file. Default: <capsule_dir>/aibom.json.",
    ),
) -> None:
    """Export a CycloneDX 1.7 AI Bill of Materials from a capsule.

    Generates an AI-SBOM describing all AI components (models, datasets,
    tools) used in the run. It can be an input to EU Cyber Resilience Act
    (CRA) SBOM work (duties apply from 2027-12-11); it covers one run, not a
    product, and does not by itself establish compliance.

    Datasets are those the run recorded (assets.jsonl, and consumed edges in
    lineage.jsonl), each once. A reference that did not resolve is marked
    unresolved and has no version or hash. A consumption record names no
    type, so such an asset is listed with nova:asset_type=not-recorded.
    Records that cannot be read are counted in the file and warned about, as
    are datasets left out to keep the file within 16 MiB.

    A run with no model call gets no model component, unless there is model
    data to carry (a model card, a digest, a --model-card URI): that goes on
    a component marked as a placeholder.

    Scope: single capsule.

    \b
    Examples:
      nova export-aibom path/to/my-capsule/
      nova export-aibom path/to/my-capsule/ --output aibom.json
    """
    from novafabric.compliance.export.aibom import AIBOMExporter

    require_readable_capsule(capsule_dir, "nova export-aibom", seal_checked=True)
    out_path = output if output is not None else capsule_dir / "aibom.json"
    if output is None:  # a named --output is checked for every command
        refuse_default_output(capsule_dir, out_path.name)

    exporter = AIBOMExporter()
    try:
        doc = exporter.build_aibom(capsule_dir)
    except Exception as exc:
        console.print(f"[red]✗[/red] AI-SBOM export failed: {escape(exc)}")
        raise typer.Exit(code=1) from exc
    echo_skipped_lines(capsule_dir, doc.left_out, "the AI-SBOM")
    echo_components_left_out(capsule_dir, doc.datasets_left_out, doc.components_left_out)

    written = exporter.export_json(doc, out_path, chosen=output is not None)
    console.print(
        f"[green]✓[/green] AI-SBOM (CycloneDX 1.7) written: {escape(written)} "
        f"({len(doc.components)} components)"
    )


# ---------------------------------------------------------------------------
# cap-009: NIST AI RMF 1.0 quantitative risk report export
# ---------------------------------------------------------------------------


def _require_manifest(capsule_dir: Path) -> None:
    """Raise unless *capsule_dir* holds a manifest that reads as a mapping.

    Without one there is no run to report on, and a proof would still be written.
    The seal is not checked here: a report over a broken seal says so itself.
    """
    from novafabric._capsule_fs import read_required_capsule_member
    from novafabric._capsule_manifest import MANIFEST_NAMES

    for name in MANIFEST_NAMES:
        text = read_required_capsule_member(capsule_dir / name, operation="compliance export")
        if text is None:
            continue
        if isinstance(_bounded_yaml.safe_load(text), dict):
            return
        break
    raise ValueError(f"no readable capsule manifest in {capsule_dir}")


# ---------------------------------------------------------------------------
# cap-010: HIPAA Safe Harbor proof export
# ---------------------------------------------------------------------------


def export_hipaa_proof_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    output: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--output",
        "-o",
        help=(
            "Path to write the HIPAA Safe Harbor proof JSON file. "
            "Default: <capsule_dir>/hipaa-proof.json."
        ),
    ),
) -> None:
    """Export a HIPAA Safe Harbor de-identification proof for a capsule.

    Generates a technical evidence artifact documenting which of the 18 HIPAA
    Safe Harbor identifier categories (45 CFR §164.514(b)) were redacted
    according to the capsule's redaction evidence, or are not assessable.

    DISCLAIMER: This is a technical evidence artifact only.  It is NOT legal
    advice, NOT a compliance certification, NOT HHS-approved, and does NOT
    guarantee HIPAA Safe Harbor legal sufficiency.

    Scope: single capsule.

    \b
    Examples:
      nova export-hipaa-proof path/to/my-capsule/
      nova export-hipaa-proof path/to/my-capsule/ --output hipaa-proof.json
    """
    from novafabric.compliance.export.hipaa_safe_harbor import HIPAASafeHarborExporter

    out_path = output if output is not None else capsule_dir / "hipaa-proof.json"
    if output is None:  # a named --output is checked for every command
        refuse_default_output(capsule_dir, out_path.name)

    exporter = HIPAASafeHarborExporter()
    try:
        _require_manifest(capsule_dir)
        proof = exporter.build_proof(capsule_dir)
    except Exception as exc:
        console.print(
            f"[red]✗[/red] HIPAA Safe Harbor proof export failed: {escape(str(exc))}",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from exc

    try:
        written = exporter.export_json(proof, out_path, chosen=output is not None)
    except Exception as exc:
        console.print(f"[red]✗[/red] Failed to write proof to {escape(out_path)}: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    redacted_count = sum(
        1 for a in proof.identifiers if a.status == "redacted"
    )
    console.print(
        f"[green]✓[/green] HIPAA Safe Harbor proof written: {escape(written)} "
        f"({escape(written.stat().st_size)} bytes, {escape(redacted_count)}/18 categories with "
        f"at least one detected instance redacted, "
        f"evidence_status={escape(proof.evidence_status)})"
    )


def export_nist_rmf_cmd(
    capsule_dir: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=False,
        dir_okay=True,
        resolve_path=True,
        help="Path to a Run Capsule directory.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        "-o",
        help="Path to write the NIST AI RMF JSON report.",
    ),
) -> None:
    """Export a NIST AI RMF 1.0 risk report from a capsule.

    Generates a quantitative risk report aligned with the NIST AI Risk
    Management Framework 1.0, covering GOVERN, MAP, MEASURE, and MANAGE.

    Scope: single capsule.

    \b
    Examples:
      nova export-nist-rmf path/to/my-capsule/ --output nist-rmf.json
    """
    from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter

    require_readable_capsule(capsule_dir, "nova export-nist-rmf", seal_checked=True)
    reporter = NISTAIRMFReporter()
    try:
        report = reporter.build_report(capsule_dir)
    except Exception as exc:
        console.print(f"[red]✗[/red] NIST AI RMF export failed: {escape(exc)}")
        raise typer.Exit(code=1) from exc

    out_path = reporter.export_json(report, output)
    score_str = (
        f"{report.overall_score:.2f}" if report.overall_score is not None else "n/a"
    )
    console.print(
        f"[green]✓[/green] NIST AI RMF report written: {escape(out_path)} "
        f"(overall={escape(score_str)}, risk_level={escape(report.risk_level)}, "
        f"metrics={len(report.metrics)})"
    )
