"""``nova safety-case`` — compile, verify, and export an Evidence-Grounded Safety Case.

Experimental (ADR-0095, slices C0-C2). The compiler core: ``build`` assembles a
Claims-Arguments-Evidence tree from a capsule, ``verify`` re-checks artifact hashes /
case_hash / invariant I1, and ``export`` renders the case as JSON or Markdown. The
evidence-bundle admissibility binding (slice C2) lives in
``novafabric.evidence.admissibility``. This ``safety_case_app`` is registered in
``cli/main.py``.
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from novafabric._bounded_read import read_regular_bytes
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.cli._output import emit_json
from novafabric.compliance.export.safety_case import render_safety_case
from novafabric.safetycase.compiler import NotACapsuleError, SafetyCaseCompiler
from novafabric.safetycase.models import SafetyCase
from novafabric.safetycase.templates import KNOWN_TEMPLATE_IDS, TemplateError
from novafabric.safetycase.verifier import (
    unchecked_replay_claims,
    verification_record,
    verify_exit_code,
    verify_safety_case,
)

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

safety_case_app = typer.Typer(
    help=(
        "Evidence-Grounded Safety Case (CAE) operations: build a case from a "
        "capsule, verify it, export it (experimental, ADR-0095)."
    ),
    no_args_is_help=True,
)


class ExportFormat(str, Enum):
    json = "json"
    markdown = "markdown"
    annex_iv = "annex-iv"
    nist_rmf = "nist-rmf"


_OutOpt = Annotated[
    Optional[Path],
    typer.Option("--output", "-o", help="Output file (default: stdout)"),
]


def _resolve_capsule(ref: str) -> Path:
    candidate = Path(ref)
    if candidate.is_dir() and (candidate / "capsule.yaml").exists():
        return candidate
    err_console.print(f"[red]Not a valid capsule directory: {safe(ref)}[/red]")
    raise typer.Exit(code=1)


def _load_case(case_file: Path) -> SafetyCase:
    """Read and validate a case file; exit 1 on any file it cannot use, never a traceback.

    A directory, FIFO or device is refused before it is opened (a FIFO would block
    the read forever); an unreadable or non-UTF-8 file is a named error.
    """
    if not case_file.exists():
        err_console.print(
            f"[red]Safety-case file not found: {escape(str(case_file))}[/red]", soft_wrap=True
        )
        raise typer.Exit(code=1)
    if not case_file.is_file():
        err_console.print(
            f"[red]Safety-case path is not a regular file: {escape(str(case_file))}[/red]",
            soft_wrap=True,
        )
        raise typer.Exit(code=1)
    try:
        data = json.loads(case_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else "not UTF-8 text"
        err_console.print(
            f"[red]Cannot read safety-case file {escape(str(case_file))}:[/red] "
            f"{escape(reason or type(exc).__name__)}",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from exc
    except RecursionError as exc:
        err_console.print("[red]Malformed safety-case JSON:[/red] nested too deeply")
        raise typer.Exit(code=1) from exc
    except json.JSONDecodeError as exc:
        err_console.print(f"[red]Malformed safety-case JSON:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    try:
        return SafetyCase.model_validate(data)
    except ValueError as exc:
        err_console.print(f"[red]Invalid safety case:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc


@safety_case_app.command("build")
def build_cmd(
    capsule: Annotated[str, typer.Argument(help="Capsule directory")],
    template: Annotated[
        str,
        typer.Option(
            "--template",
            help=f"Template id: one of {', '.join(KNOWN_TEMPLATE_IDS)}",
        ),
    ] = "clymer-generic-v0",
    output: _OutOpt = None,
    replay_pubkey: Annotated[
        Optional[list[Path]],
        typer.Option(
            "--replay-pubkey",
            help=(
                "PEM ed25519 public key a re-performance attestation must be signed by "
                "to count (repeatable). Without one, a replay attestation is UNKNOWN."
            ),
            exists=True,
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Compile a safety case from a capsule against a CAE template.

    Backing states are assigned mechanically from the evidence's content; an
    unresolved template leaf becomes an honest UNSUPPORTED claim. An eval is
    SUPPORTED only when its whole confidence interval clears the pass threshold;
    a completeness assertion with dropped events is CONTESTED; a seal counts only
    when ``.seal/`` verifies; a replay attestation counts only when signed by a
    ``--replay-pubkey`` key over this capsule.

    Scope: single capsule.

    \b
    Examples:
      nova safety-case build path/to/capsule --template clymer-generic-v0
      nova safety-case build 01HX... --template eu-ai-act-annex-iv-v0 -o safety-case.json
      nova safety-case build 01HX... --replay-pubkey ed25519.pub.pem
    """
    capsule_dir = _resolve_capsule(capsule)
    try:
        keys = [read_regular_bytes(path) for path in replay_pubkey or []]
    except OSError as exc:
        err_console.print(f"[red]Failed to read --replay-pubkey:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    try:
        case = SafetyCaseCompiler(replay_public_keys=keys).build(capsule_dir, template)
    except TemplateError as exc:
        err_console.print(f"[red]Template error:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    except NotACapsuleError as exc:
        err_console.print(f"[red]Not a capsule:[/red] {safe(exc)}")
        raise typer.Exit(code=1) from exc
    payload = json.dumps(case.to_record(), indent=2)
    if output:
        output.write_text(payload + "\n")
        console.print(
            f"[green]✓[/green] Safety case ({escape(case.template_id)}) → {escape(output)} "
            # Escaped: Rich reads `[top claim: …]` as a tag and drops it.
            f"\\[top claim: {escape(_state_of(case, case.top_claim_id))}]",
            soft_wrap=True,
        )
    else:
        typer.echo(payload)


_SELF_HASH_NOTE = (
    "Note: case_hash is a self-hash, not a signature: whoever edits the case can recompute it. "
    "Authenticity comes from the capsule seal, which this command does not check "
    "(`nova verify <capsule>`)."
)


@safety_case_app.command("verify")
def verify_cmd(
    # readable=False: Typer's Path default makes Click refuse an unreadable
    # file with exit 2 before _load_case can report it as the documented exit 1.
    case_file: Annotated[
        Path, typer.Argument(help="Safety-case JSON file", readable=False)
    ],
    capsule: Annotated[
        str, typer.Option("--capsule", help="Capsule directory the case was built from")
    ],
    json_out: Annotated[bool, typer.Option("--json", help="Emit the verdict as JSON.")] = False,
) -> None:
    """Re-verify a safety case against its capsule: artifacts, case_hash, I1, subject.

    Every artifact the case names is re-hashed (read no-follow inside the capsule;
    a path outside it is refused); every reference must resolve; and the case's
    subject must be this capsule (its capsule.yaml hash, and the run id).

    Exit codes: 0 OK; 1 the capsule or case file is missing, unreadable or not a
    safety case; 3 case_hash mismatch; 4 artifact failure; 5 I1 violation;
    6 the case describes another capsule (or the capsule changed since);
    7 the case is intact but holds a replay claim its attestation no longer backs
    (stale, not tampered: it was compiled before replay claims were checked against
    the comparison evidence; rebuild it).

    \b
    Examples:
      nova safety-case verify safety-case.json --capsule path/to/capsule
    """
    capsule_dir = _resolve_capsule(capsule)
    case = _load_case(case_file)
    verdict = verify_safety_case(case, capsule_dir)
    if json_out:
        emit_json(json.dumps(verification_record(verdict)))
    else:
        if verdict.ok:
            console.print(f"[green]✓[/green] {escape(verdict.summary())}")
        else:
            console.print(f"[red]✗[/red] {escape(verdict.summary())}")
        if verdict.case_hash_ok:
            console.print(_SELF_HASH_NOTE, soft_wrap=True, highlight=False)
    raise typer.Exit(code=verify_exit_code(verdict))


@safety_case_app.command("export")
def export_cmd(
    # readable=False: Typer's Path default makes Click refuse an unreadable
    # file with exit 2 before _load_case can report it as the documented exit 1.
    case_file: Annotated[
        Path, typer.Argument(help="Safety-case JSON file", readable=False)
    ],
    fmt: Annotated[
        ExportFormat, typer.Option("--format", help="Output format")
    ] = ExportFormat.markdown,
    output: _OutOpt = None,
    stored: Annotated[
        bool,
        typer.Option(
            "--stored",
            help=(
                "json only: the record as compiled, marked "
                "presentation=stored-not-a-statement-of-support"
            ),
        ),
    ] = False,
) -> None:
    """Render a safety case as JSON, Markdown, an EU AI Act Annex IV section, or a
    NIST AI RMF report.

    Backing states render honestly: a CONTESTED claim surfaces its contest reason and
    an UNSUPPORTED claim is never laundered into "compliant".

    \b
    Examples:
      nova safety-case export safety-case.json --format markdown
      nova safety-case export safety-case.json --format annex-iv
      nova safety-case export safety-case.json --format nist-rmf
      nova safety-case export safety-case.json --format json -o case.json
    """
    if stored and fmt is not ExportFormat.json:
        err_console.print("[red]--stored applies to --format json only.[/red]")
        raise typer.Exit(code=2)
    case = _load_case(case_file)
    stale = unchecked_replay_claims(case)
    if stale:
        shown = "as compiled (--stored)" if stored else "as UNKNOWN"
        err_console.print(
            f"[yellow]Stale replay claim(s): {safe(', '.join(sorted(stale)))}.[/yellow] "
            "This case was compiled before replay claims were checked against the "
            f"comparison evidence; the export shows them {safe(shown)}. Rebuild the case."
        )
    rendered = render_safety_case(case, fmt.value, stored=stored)
    if output:
        output.write_text(rendered + "\n")
        console.print(f"[green]✓[/green] Exported {escape(fmt.value)} → {escape(output)}")
    else:
        typer.echo(rendered)


# --- rendering helpers -------------------------------------------------------


def _state_of(case: SafetyCase, claim_id: str) -> str:
    claim = case.get_claim(claim_id)
    return claim.backing_state.value if claim is not None else "UNKNOWN"
