"""CLI command: nova suggest-register.

Analyzes one or more captured run capsules and suggests assets to register.
Three modes:
  Interactive (default)   — prompts per suggestion, y/n/e(dit)/s(kip)
  --draft-only            — write draft YAML files without registering
  --auto                  — register all suggestions above --min-confidence
"""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._oneline import question_text
from novafabric._paths import default_capsule_dir
from novafabric._safe_path import capsule_ref_path, publish_bytes
from novafabric.capsule._held import check_held_output
from novafabric.cli._capsule_check import warn_skipped_lines
from novafabric.cli._key_notice import print_warning
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_directory
from novafabric.cli._sealed_output import refuse_chosen_directory
from novafabric.registry.suggestion_engine import RegistrationSuggestion, SuggestionEngine

#: What registering one draft did.
Outcome = Literal["registered", "duplicate", "failed"]

#: A captured name may hold ``:warning:``, which must not become a sign.
console = Console(emoji=False)


def _shown(value: object) -> str:
    """*value*, which a captured run may have chosen, literally and on one line.

    The user reads it to decide what to register.
    """
    return escape(question_text(value))


def suggest_register_cmd(
    capsule_ref: Annotated[
        Optional[str],
        typer.Argument(
            help=(
                "Run ID or path to capsule directory. "
                "Omit to scan the 10 most recent capsules."
            )
        ),
    ] = None,
    output_dir: Annotated[
        Optional[Path],
        typer.Option("--output-dir", "-o", help="Directory for draft YAML files"),
    ] = None,
    draft_only: Annotated[
        bool,
        typer.Option("--draft-only", help="Write draft YAML files without registering"),
    ] = False,
    auto: Annotated[
        bool,
        typer.Option(
            "--auto",
            help="Register all suggestions above --min-confidence without prompting",
        ),
    ] = False,
    min_confidence: Annotated[
        float,
        typer.Option("--min-confidence", help="Minimum confidence score (0.0–1.0) for --auto mode"),
    ] = 0.8,
    skip_types: Annotated[
        Optional[str],
        typer.Option(
            "--skip-types",
            help="Comma-separated asset types to skip (e.g. prompt,agent)",
        ),
    ] = None,
    runs_dir: Annotated[
        Optional[Path],
        typer.Option("--runs-dir", help="Base directory containing capsules (default: $NOVAFABRIC_HOME/capsules)."),  # noqa: E501
    ] = None,
) -> None:
    """Analyse captured capsules and suggest missing asset registrations.

    Inspects capsule evidence to infer which assets (models, tools, datasets)
    were used and generates draft YAML specs for review. Inverts the
    normal "register first" workflow: capture first, let the registry fill
    from evidence.

    Scope: one or more capsules.

    \b
    Examples:
      # Suggest registrations from a single capsule (interactive)
      nova suggest-register <run-id>

      # Write draft YAML files without registering
      nova suggest-register --draft-only <run-id>

      # Auto-register all suggestions above 80% confidence
      nova suggest-register --auto --min-confidence 0.8 <run-id>
    """
    from novafabric.registry.store import get_db_path

    require_directory(runs_dir, "--runs-dir", must_exist=True)
    db_path = get_db_path()
    base_dir = runs_dir or default_capsule_dir()
    skip_set = {t.strip() for t in (skip_types or "").split(",") if t.strip()}

    engine = SuggestionEngine()

    if capsule_ref is not None:
        capsule_dir = capsule_ref_path(capsule_ref, base_dir)
        if not capsule_dir.is_dir():
            console.print(f"[red]Capsule not found:[/red] {escape(capsule_ref)}")
            raise typer.Exit(1)
        suggestions = engine.analyze(capsule_dir, db_path=db_path)
        warn_skipped_lines(
            capsule_dir, ("model-calls.jsonl", "tool-calls.jsonl"), "these suggestions"
        )
    else:
        suggestions = engine.analyze_recent(base_dir, db_path=db_path, limit=10)

    # Apply skip-types filter
    suggestions = [s for s in suggestions if s.asset_type not in skip_set]

    if not suggestions:
        console.print("[green]No unregistered assets detected.[/green]")
        return

    _print_summary_table(suggestions)
    shared = _shared_names(suggestions)
    if output_dir is None:  # every branch below drafts into the default directory
        refuse_chosen_directory(Path(".novafabric/drafts"))

    drafts = output_dir or Path(".novafabric/drafts")

    if draft_only:
        _write_drafts(suggestions, drafts)
        return

    if auto:
        eligible = [s for s in suggestions if s.confidence >= min_confidence]
        if not eligible:
            console.print(
                f"[yellow]No suggestions with confidence ≥ {min_confidence:.1f}.[/yellow]"
            )
            return
        _check_drafts(eligible, drafts, shared)
        auto_outcomes: Counter[Outcome] = Counter(
            _register_suggestion(s, output_dir, db_path, shared) for s in eligible
        )
        _print_outcomes(auto_outcomes)
        # A CI step must not pass when a registration failed (review cli-b-14).
        if auto_outcomes["failed"]:
            raise typer.Exit(1)
        return

    # Interactive mode
    draft_dir = drafts
    _check_drafts(suggestions, draft_dir, shared)
    draft_dir.mkdir(parents=True, exist_ok=True)
    outcomes: Counter[Outcome] = Counter()
    skipped = 0
    for i, s in enumerate(suggestions, 1):
        header = (
            f"\n[bold][{i}/{len(suggestions)}][/bold] {_shown(s.asset_type)}: "
            f"[cyan]{_shown(s.detected_name)}[/cyan]  "
            f"({s.call_count} calls, confidence {s.confidence:.0%})"
        )
        console.print(header, soft_wrap=True)
        for w in s.warnings:
            console.print(f"  [yellow]⚠[/yellow] {_shown(w)}", soft_wrap=True)
        choice = typer.prompt(
            "  Register? [y/n/e(dit)/s(kip)]",
            default="n",
        ).strip().lower()
        if choice == "y":
            outcomes[_register_suggestion(s, draft_dir, db_path, shared)] += 1
        elif choice in ("e", "edit"):
            draft_path = _write_single_draft(s, draft_dir, shared)
            console.print(f"  Draft written to: {_shown(draft_path)}", soft_wrap=True)
            _open_editor(draft_path)
            if typer.confirm("  Register from edited spec?", default=True):
                outcomes[_register_from_file(draft_path, db_path)] += 1
        else:
            skipped += 1
            console.print("  → Skipped")

    _print_outcomes(outcomes, skipped=skipped)
    if outcomes["failed"]:
        raise typer.Exit(1)


def _print_outcomes(outcomes: Counter[Outcome], *, skipped: int | None = None) -> None:
    parts = [
        f"{outcomes['registered']} registered",
        f"{outcomes['duplicate']} already registered",
        f"{outcomes['failed']} failed",
    ]
    if skipped is not None:
        parts.append(f"{skipped} skipped")
    console.print(f"\nDone. {escape(', '.join(parts))}.")


def _print_summary_table(suggestions: list[RegistrationSuggestion]) -> None:
    table = Table(show_header=True, header_style="bold")
    table.add_column("Type", style="cyan", width=10)
    table.add_column("Name", style="white")
    table.add_column("Version", style="dim")
    table.add_column("Calls", justify="right", style="yellow")
    table.add_column("Confidence", justify="right")
    for s in suggestions:
        table.add_row(
            _shown(s.asset_type),
            _shown(s.detected_name),
            _shown(s.detected_version),
            str(s.call_count),
            f"{s.confidence:.0%}",
        )
    console.print(table)


def _write_drafts(
    suggestions: list[RegistrationSuggestion], output_dir: Path
) -> None:
    shared = _shared_names(suggestions)
    _check_drafts(suggestions, output_dir, shared)
    output_dir.mkdir(parents=True, exist_ok=True)
    for s in suggestions:
        path = _write_single_draft(s, output_dir, shared)
        console.print(f"  Draft: {_shown(path)}", soft_wrap=True)
    console.print(
        f"\n{len(suggestions)} draft(s) written to {_shown(output_dir)}/", soft_wrap=True
    )
    console.print("Edit them, then run: nova register <file>")


def _shared_names(suggestions: list[RegistrationSuggestion]) -> set[tuple[str, str]]:
    """(type, name) pairs suggested in more than one version."""
    versions = {(s.asset_type, s.detected_name, s.detected_version) for s in suggestions}
    counts = Counter((asset_type, name) for asset_type, name, _ in versions)
    return {key for key, n in counts.items() if n > 1}


def _write_single_draft(
    s: RegistrationSuggestion,
    output_dir: Path,
    shared: set[tuple[str, str]] | None = None,
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = _draft_path(s, output_dir, shared)
    _write_unless_edited(path, s.draft_spec_yaml.encode())
    return path


def _draft_path(
    s: RegistrationSuggestion, output_dir: Path, shared: set[tuple[str, str]] | None
) -> Path:
    stem = f"{s.asset_type}-{s.detected_name}"
    if shared and (s.asset_type, s.detected_name) in shared:
        stem = f"{stem}-{s.detected_version}"
    return output_dir / f"{stem.replace('/', '-')}.yaml"


def _check_drafts(
    suggestions: list[RegistrationSuggestion],
    output_dir: Path,
    shared: set[tuple[str, str]],
) -> None:
    """Refuse, before the first is written, a draft that a hold keeps as it is."""
    paths = ((_draft_path(s, output_dir, shared), s) for s in suggestions)
    check_held_output(
        *(path for path, s in paths if not _is_edited(path, s.draft_spec_yaml.encode()))
    )


def _is_edited(path: Path, body: bytes) -> bool:
    """Whether *path* is a draft the user may have edited, which is left as it is.

    The first line records the digest of what was generated below it; only a file
    that still matches is replaced. A draft without that line counts as edited.
    """
    if not path.exists():
        return False
    current = path.read_bytes()
    first, _, rest = current.partition(b"\n")
    return current != body and first != _digest_line(rest)


def _write_unless_edited(path: Path, body: bytes) -> None:
    """Write a draft, keeping an existing one that the user may have edited."""
    if _is_edited(path, body):
        console.print(
            f"  [yellow]Kept your draft[/yellow] {_shown(path)} "
            "(delete it to generate it again)",
            soft_wrap=True,
        )
        return
    # The name is made from the suggestion, so nothing is written through a link there.
    publish_bytes(path, _digest_line(body) + b"\n" + body, chosen=False, parents=False)


def _digest_line(body: bytes) -> bytes:
    return b"# generated draft, sha256 " + hashlib.sha256(body).hexdigest().encode()


def _register_suggestion(
    s: RegistrationSuggestion,
    draft_dir: Path | None,
    db_path: Path | None,
    shared: set[tuple[str, str]] | None = None,
) -> Outcome:
    draft_dir = draft_dir or Path(".novafabric/drafts")
    draft_path = _write_single_draft(s, draft_dir, shared)
    return _register_from_file(draft_path, db_path)


def _register_from_file(spec_path: Path, db_path: Path | None) -> Outcome:
    """Register one draft; return what happened, never raise."""
    from novafabric.registry.service import (
        DuplicateAssetError,
        VersionReuseError,
        register_asset,
    )
    from novafabric.spec.validator import SpecValidationError, validate_spec

    try:
        spec = validate_spec(spec_path)
        register_asset(spec, spec_path=spec_path, db_path=db_path, warn=print_warning)
    except SpecValidationError as exc:
        # A YAML error takes several lines and names the draft, which is named after the
        # captured asset. The next question follows it.
        problem = str(exc).replace(spec_path.name, question_text(spec_path.name))
        console.print(
            f"  [red]Validation error:[/red] {_shown(' '.join(problem.split()))}", soft_wrap=True
        )
        return "failed"
    except VersionReuseError as exc:
        # A subclass of DuplicateAssetError, but nothing is registered: a refusal.
        console.print(f"  [red]Refused:[/red] {_shown(exc)}", soft_wrap=True)
        return "failed"
    except DuplicateAssetError:
        console.print("  [yellow]Already registered[/yellow] (skipped)")
        return "duplicate"
    except Exception as exc:
        console.print(f"  [red]Error:[/red] {_shown(exc)}", soft_wrap=True)
        return "failed"
    console.print(
        f"  [green]✓[/green] Registered {_shown(f'{spec.name}@{spec.version}')}", soft_wrap=True
    )
    return "registered"


def _open_editor(path: Path) -> None:
    editor = os.environ.get("EDITOR") or os.environ.get("VISUAL") or "nano"
    try:
        # EDITOR may carry arguments ("code --wait"); a whole value that is itself
        # a program is kept as one word, spaces and all.
        # Never an empty command: that would run the draft itself.
        command = [editor] if shutil.which(editor) else shlex.split(editor) or [editor]
        subprocess.run([*command, str(path)], check=False)
    except (FileNotFoundError, ValueError):
        console.print(
            f"  [dim]Editor '{_shown(editor)}' not found — edit {_shown(path)} manually.[/dim]",
            soft_wrap=True,
        )
