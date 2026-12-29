"""``nova evidence k8s-audit`` — derived evidence from an exported audit log (experimental).

Offline only: every command reads local files and calls nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console

from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_incomplete import is_unfinished_capture, unredacted_capsule_message
from novafabric.cli._markup import safe
from novafabric.cli._output import emit_json
from novafabric.cli.evidence_runai import _fail, _would_overwrite
from novafabric.evidence.k8s_audit import (
    MAX_AUDIT_BYTES,
    K8sAuditSourceError,
    Scope,
    Verification,
    _read_source,
    derive_k8s_audit_evidence,
    verify_k8s_audit_evidence,
)
from novafabric.evidence.k8s_tool_binding import BindingReport, bind_tool_calls_to_k8s_audit
from novafabric.evidence.runai import verification_record
from novafabric.evidence.signing import LocalSigner

console = Console(emoji=False)

#: A statement repeats only allow-listed fields, so it cannot need more than the sources.
_MAX_ENVELOPE_BYTES = 4 * MAX_AUDIT_BYTES
_MAX_KEY_BYTES = 64 * 1024
_EXIT_CODES = {"PASS": 0, "INVALID": 1, "UNKNOWN": 3}

k8s_audit_app = typer.Typer(
    help="Derived evidence from an exported Kubernetes API audit log (experimental).",
    no_args_is_help=True,
)

_StatementOpt = Annotated[
    Path, typer.Option("--statement", help="Signed statement from `k8s-audit import`")
]
_PubkeyOpt = Annotated[
    Optional[Path], typer.Option("--pubkey", help="Public key you trust (PEM)")
]
_AuditOpt = Annotated[
    Optional[Path], typer.Option("--audit", help="The audit log that was imported")
]
_OtlpOpt = Annotated[
    Optional[Path], typer.Option("--otlp", help="The OTLP/JSON trace export that was imported")
]


def _load(statement: Path, pubkey: Path | None) -> tuple[Any, bytes | None]:
    try:
        envelope = json.loads(_read_source(statement, _MAX_ENVELOPE_BYTES))
        public_pem = _read_source(pubkey, _MAX_KEY_BYTES) if pubkey is not None else None
    except K8sAuditSourceError as exc:
        raise _fail(exc) from exc
    except (ValueError, RecursionError) as exc:
        raise _fail(f"{statement.name}: not JSON") from exc
    return envelope, public_pem


def _covers(scope: Scope) -> str:
    bounds = [
        f"{word} {when}"
        for word, when in (("from", scope.since), ("before", scope.until))
        if when is not None
    ]
    return (
        f"covers namespaces {', '.join(scope.namespaces)}; "
        f"{' '.join(bounds) if bounds else 'no time range'}; left out: "
        f"{scope.out_of_scope_events} of other namespaces, "
        f"{scope.out_of_range_events} outside the range, {scope.undated_events} undated"
    )


def _report(result: Verification) -> None:
    detail = f" ({', '.join(result.reasons)})" if result.reasons else ""
    console.print(f"{safe(result.status)}{safe(detail)}", soft_wrap=True)
    if result.scope is not None:
        console.print(safe(_covers(result.scope)), soft_wrap=True)
    if _EXIT_CODES[result.status]:
        raise typer.Exit(code=_EXIT_CODES[result.status])


@k8s_audit_app.command("import")
def k8s_audit_import_cmd(
    audit: Annotated[Path, typer.Option("--audit", help="Exported audit log (JSON lines)")],
    namespace: Annotated[
        list[str],
        typer.Option("--namespace", help="Namespace you may read; repeat for more than one"),
    ],
    key: Annotated[Path, typer.Option("--key", help="Ed25519 private key (PEM)")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Signed statement to write")],
    otlp: Annotated[
        Optional[Path],
        typer.Option("--otlp", help="OTLP/JSON trace export; needed to link tool calls"),
    ] = None,
    collected_at: Annotated[
        Optional[str], typer.Option("--collected-at", help="When the log was exported")
    ] = None,
    since: Annotated[
        Optional[str],
        typer.Option(
            "--since", help="Copy events received at or after this ISO 8601 time (no zone = UTC)"
        ),
    ] = None,
    until: Annotated[
        Optional[str],
        typer.Option(
            "--until", help="Copy events received before this ISO 8601 time (no zone = UTC)"
        ),
    ] = None,
) -> None:
    """Sign a derived statement about an exported audit log.

    The statement is written whatever the result. Exit codes: 0 PASS,
    1 INVALID, 2 nothing written (unusable input), 3 UNKNOWN.

    \b
    Example:
      nova evidence k8s-audit import --audit audit.jsonl --namespace agents \\
        --otlp trace.json --key ed25519.pem -o k8s-audit.intoto.json
    """
    inputs = (audit, key) if otlp is None else (audit, otlp, key)
    if _would_overwrite(output, inputs):
        raise _fail(f"{output} is one of the input files; choose another output path")
    try:
        signer = LocalSigner(key)
        envelope = derive_k8s_audit_evidence(
            audit,
            namespaces=namespace,
            otlp_trace=otlp,
            collected_at=collected_at,
            since=since,
            until=until,
            signer=signer,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(envelope, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise _fail(exc) from exc
    result = verify_k8s_audit_evidence(
        envelope,
        trusted_public_key_pem=signer.public_pem,
        audit_log=audit,
        otlp_trace=otlp,
    )
    console.print(f"Wrote {safe(output)}", soft_wrap=True)
    _report(result)


@k8s_audit_app.command("verify")
def k8s_audit_verify_cmd(
    statement: Annotated[Path, typer.Argument(help="Signed statement from `k8s-audit import`")],
    pubkey: _PubkeyOpt = None,
    audit: _AuditOpt = None,
    otlp: _OtlpOpt = None,
    json_out: Annotated[bool, typer.Option("--json", help="Emit the result as JSON.")] = False,
) -> None:
    """Check a derived statement offline against its sources and a pinned key.

    Exit codes: 0 PASS, 1 INVALID, 2 statement or key unreadable, 3 UNKNOWN.
    """
    envelope, public_pem = _load(statement, pubkey)
    result = verify_k8s_audit_evidence(
        envelope, trusted_public_key_pem=public_pem, audit_log=audit, otlp_trace=otlp
    )
    if json_out:
        record = verification_record(result)
        if result.scope is not None:
            record["scope"] = result.scope.model_dump(mode="json")
        emit_json(json.dumps(record))
        raise typer.Exit(code=_EXIT_CODES[result.status])
    _report(result)


def _exit_code(report: BindingReport) -> int:
    if report.audit_evidence.status == "INVALID" or any(
        call.authorization == "denied" for call in report.calls
    ):
        return 1
    # No calls at all establishes nothing, so it is not a pass.
    allowed = bool(report.calls) and all(c.authorization == "allowed" for c in report.calls)
    return 0 if allowed and report.audit_evidence.status == "PASS" else 3


@k8s_audit_app.command("bind")
def k8s_audit_bind_cmd(
    capsule: Annotated[Path, typer.Argument(help="Run Capsule with recorded MCP tool calls")],
    statement: _StatementOpt,
    pubkey: _PubkeyOpt = None,
    audit: _AuditOpt = None,
    otlp: _OtlpOpt = None,
    expected_user: Annotated[
        Optional[str], typer.Option("--expected-user", help="API user that should have acted")
    ] = None,
    output: Annotated[
        Optional[Path], typer.Option("--output", "-o", help="Report file (default: stdout)")
    ] = None,
) -> None:
    """Report what the audit evidence shows about each recorded MCP tool call.

    The JSON report is not signed: run the command again on the same files to
    check it. The capsule is only read, and its seal is not checked.

    Exit codes: 0 evidence PASS and every call allowed, 1 evidence INVALID or a
    call denied, 2 input unreadable or output refused, 3 anything not established.
    """
    if is_unfinished_capture(capsule):
        raise _fail(unredacted_capsule_message("nova evidence k8s-audit bind", capsule))
    envelope, public_pem = _load(statement, pubkey)
    if output is not None:
        inputs = tuple(p for p in (statement, pubkey, audit, otlp) if p is not None)
        if _would_overwrite(output, inputs):
            raise _fail(f"{output} is one of the input files; choose another output path")
        # A hard link outside the capsule is still one of its files.
        if output.resolve().is_relative_to(capsule.resolve()) or _would_overwrite(
            output, tuple(capsule.rglob("*"))
        ):
            raise _fail(f"{output} is inside the capsule; choose another output path")
    try:
        report = bind_tool_calls_to_k8s_audit(
            capsule,
            envelope,
            trusted_public_key_pem=public_pem,
            audit_log=audit,
            otlp_trace=otlp,
            expected_user=expected_user,
        )
        text = json.dumps(report.model_dump(mode="json"), indent=2) + "\n"
        if output is None:
            typer.echo(text, nl=False)
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text, encoding="utf-8")
    except (OSError, ValueError, CapsuleEntryError) as exc:
        raise _fail(exc) from exc
    code = _exit_code(report)
    if code:
        raise typer.Exit(code=code)
