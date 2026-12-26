"""``nova evidence runai`` — derived evidence from exported Run:ai records (experimental).

Offline only: both commands read local files and call nothing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric.capsule._manifest_write import sealed_capsule_protecting
from novafabric.cli._markup import safe
from novafabric.cli._output import emit_json
from novafabric.evidence.k8s_audit import K8sAuditSourceError, _read_source
from novafabric.evidence.runai import (
    MAX_SOURCE_BYTES,
    RunAISourceError,
    derive_runai_evidence,
    verification_record,
    verify_runai_evidence,
)
from novafabric.evidence.signing import LocalSigner

console = Console(emoji=False)

#: A statement repeats only allow-listed fields, so it cannot need more than the sources.
_MAX_ENVELOPE_BYTES = 4 * MAX_SOURCE_BYTES
_EXIT_CODES = {"PASS": 0, "INVALID": 1, "UNKNOWN": 3}
_EXIT_UNREADABLE = 2

runai_app = typer.Typer(
    help="Derived evidence from exported Run:ai workload and audit records (experimental).",
    no_args_is_help=True,
)

_WorkloadsOpt = Annotated[
    Path, typer.Option("--workloads", help="Run:ai workload list export (JSON)")
]
_AuditOpt = Annotated[Path, typer.Option("--audit", help="Run:ai audit log export (JSON)")]


def _fail(message: object) -> typer.Exit:
    console.print(f"[red]✗[/red] {safe(message)}", soft_wrap=True)
    return typer.Exit(code=_EXIT_UNREADABLE)


def _would_overwrite(output: Path, inputs: tuple[Path, ...]) -> bool:
    return output.exists() and any(p.exists() and os.path.samefile(output, p) for p in inputs)


@runai_app.command("import")
def runai_import_cmd(
    workloads: _WorkloadsOpt,
    audit: _AuditOpt,
    source_version: Annotated[
        str, typer.Option("--source-version", help="Run:ai version that wrote the exports")
    ],
    cluster_id: Annotated[str, typer.Option("--cluster-id", help="Expected cluster ID")],
    project_id: Annotated[str, typer.Option("--project-id", help="Expected project ID")],
    workload_id: Annotated[str, typer.Option("--workload-id", help="Workload ID to import")],
    audit_entity_type: Annotated[
        str,
        typer.Option(
            "--audit-entity-type",
            help="The entity_type value your audit log uses for workloads",
        ),
    ],
    key: Annotated[Path, typer.Option("--key", help="Ed25519 private key (PEM)")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Signed statement to write")],
    collected_at: Annotated[
        Optional[str], typer.Option("--collected-at", help="When the exports were taken")
    ] = None,
    capsule: Annotated[
        Optional[Path],
        typer.Option(
            "--capsule",
            help="Run Capsule to name in the statement (you state the link; seal it first)",
        ),
    ] = None,
) -> None:
    """Sign a derived statement about one workload from saved Run:ai exports.

    The statement is written whatever the result. Exit codes: 0 PASS,
    1 INVALID, 2 nothing written (unusable input or capsule), 3 UNKNOWN.

    \b
    Example:
      nova evidence runai import --workloads workloads.json --audit audit.json \\
        --source-version 3.0 --cluster-id C --project-id P --workload-id W \\
        --audit-entity-type workload --key ed25519.pem -o runai.intoto.json
    """
    if sealed_capsule_protecting(output) is not None:
        raise _fail(f"{output} is inside a sealed capsule; choose another output path")
    if _would_overwrite(output, (workloads, audit, key)):
        raise _fail(f"{output} is one of the input files; choose another output path")
    if capsule is not None and output.resolve().is_relative_to(capsule.resolve()):
        # Writing there would change the root the statement is about to name.
        raise _fail(f"{output} is inside the capsule to bind; choose another output path")
    try:
        signer = LocalSigner(key)
        envelope = derive_runai_evidence(
            workloads,
            audit,
            source_version=source_version,
            cluster_id=cluster_id,
            project_id=project_id,
            workload_id=workload_id,
            audit_entity_type=audit_entity_type,
            collected_at=collected_at,
            signer=signer,
            capsule_dir=capsule,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(envelope, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise _fail(exc) from exc
    result = verify_runai_evidence(
        envelope,
        trusted_public_key_pem=signer.public_pem,
        workload_export=workloads,
        audit_export=audit,
        capsule_dir=capsule,
    )
    console.print(f"Wrote {safe(output)}", soft_wrap=True)
    _report(result.status, result.reasons)


@runai_app.command("verify")
def runai_verify_cmd(
    statement: Annotated[Path, typer.Argument(help="Signed statement from `runai import`")],
    pubkey: Annotated[
        Optional[Path], typer.Option("--pubkey", help="Public key you trust (PEM)")
    ] = None,
    workloads: Annotated[
        Optional[Path], typer.Option("--workloads", help="The workload export that was imported")
    ] = None,
    audit: Annotated[
        Optional[Path], typer.Option("--audit", help="The audit export that was imported")
    ] = None,
    capsule: Annotated[
        Optional[Path], typer.Option("--capsule", help="The Run Capsule the statement names")
    ] = None,
    bundle: Annotated[
        Optional[Path],
        typer.Option("--bundle", help="An Evidence Bundle of the capsule the statement names"),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", help="Emit the result as JSON.")] = False,
) -> None:
    """Check a derived statement offline against the exports and a pinned key.

    A statement that names a capsule also needs --capsule or --bundle for PASS.

    Exit codes: 0 PASS, 1 INVALID, 2 statement or key unreadable, 3 UNKNOWN.
    """
    try:
        envelope = json.loads(_read_source(statement, _MAX_ENVELOPE_BYTES))
        public_pem = _read_source(pubkey, MAX_SOURCE_BYTES) if pubkey is not None else None
    except (K8sAuditSourceError, RunAISourceError) as exc:
        raise _fail(exc) from exc
    except (ValueError, RecursionError) as exc:
        raise _fail(f"{statement.name}: not JSON") from exc
    result = verify_runai_evidence(
        envelope,
        trusted_public_key_pem=public_pem,
        workload_export=workloads,
        audit_export=audit,
        capsule_dir=capsule,
        bundle=bundle,
    )
    if json_out:
        emit_json(json.dumps(verification_record(result)))
        raise typer.Exit(code=_EXIT_CODES[result.status])
    _report(result.status, result.reasons)


def _report(status: str, reasons: list[str]) -> None:
    detail = f" ({', '.join(reasons)})" if reasons else ""
    console.print(f"{safe(status)}{safe(detail)}", soft_wrap=True)
    if _EXIT_CODES[status]:
        raise typer.Exit(code=_EXIT_CODES[status])
