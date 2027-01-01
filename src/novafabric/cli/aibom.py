from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._capsule_fs import capsule_roots_held, iter_capsule_dirs
from novafabric._capsule_incomplete import (
    RUNNING,
    folders_without_manifest,
    left_out_message,
)
from novafabric._command_line import gap, nova_command
from novafabric._paths import default_capsule_dir
from novafabric.capsule._manifest_write import is_sealed
from novafabric.cli._capsule_check import (
    capsule_problem,
    echo_components_left_out,
    echo_skipped_lines,
    require_readable_capsule,
)
from novafabric.cli._markup import safe
from novafabric.cli._output import emit_json
from novafabric.cli._path_arg import require_local_path
from novafabric.cli._sealed_output import held_output_reason, sealed_default_refusal

console = Console(emoji=False)
_EXPORT_OUTSIDE = nova_command(
    "nova export-aibom", gap("capsule_dir"), options=[("--output", gap("path"))]
)

aibom_app = typer.Typer(
    name="aibom",
    help="AI Bill of Materials (AI-SBOM) — CycloneDX ML-BOM v1.7 status and coverage.",
    no_args_is_help=True,
)

# SBOM duties apply from this date (Art. 71(2)); Art. 14 reporting from 2026-09-11.
_CRA_DEADLINE = "2027-12-11"
_SPEC_VERSION = "CycloneDX ML-BOM 1.7 (ECMA-424 2nd Edition)"
_REGULATION = "EU Cyber Resilience Act (Regulation 2024/2847)"

_AIBOM_FILENAME = "aibom.json"


def _aibom_state(capsule: Path) -> str:
    """``"missing"``, ``"valid"`` or ``"invalid"`` for a capsule's ``aibom.json``.

    Valid means the file parses as a JSON object and passes
    :meth:`AIBOMExporter.validate` (the ``nova aibom validate`` check). An empty,
    corrupt or schema-invalid file, or one that cannot be read safely (a link, a
    FIFO), is invalid: it used to count as coverage because it existed.
    """
    from novafabric._capsule_fs import CapsuleEntryError, read_required_capsule_member
    from novafabric.compliance.export.aibom import AIBOMExporter

    try:
        text = read_required_capsule_member(
            capsule / _AIBOM_FILENAME, operation="aibom status"
        )
    except (CapsuleEntryError, OSError):
        return "invalid"
    if text is None:
        return "missing"
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):  # RecursionError: nested too deeply to parse
        return "invalid"
    if not isinstance(payload, dict):
        return "invalid"
    try:
        errors = AIBOMExporter.validate(payload)
    except (AttributeError, TypeError, ValueError):  # a nested field of the wrong type
        return "invalid"
    return "invalid" if errors else "valid"


class _HeldError(typer.BadParameter):
    """A legal hold or WORM lock keeps the ``aibom.json`` that is there."""


def _count_linked_capsules(capsules_dir: Path) -> int:
    """Links in *capsules_dir* to a capsule directory; the scan does not follow them."""
    if not capsules_dir.is_dir():
        return 0
    # os.path: before Python 3.14 Path.is_file raises for a target that cannot be searched.
    return sum(
        1 for e in capsules_dir.iterdir()
        if e.is_symlink() and os.path.isfile(e / "capsule.yaml")
    )


def _count_capsule_coverage(capsules_dir: Path) -> tuple[int, int, int, int]:
    """Return (total, with a valid AIBOM, with an invalid one, sealed without one).

    A sealed capsule without an AIBOM is not "missing" one: it takes no new
    file, so its AIBOM is written outside it, where this count does not look.
    """
    if not capsules_dir.is_dir():
        return 0, 0, 0, 0
    total = 0
    covered = 0
    invalid = 0
    sealed = 0
    for entry in iter_capsule_dirs(capsules_dir):
        total += 1
        state = _aibom_state(entry)
        if state == "valid":
            covered += 1
        elif state == "invalid":
            invalid += 1
        elif is_sealed(entry):
            sealed += 1
    return total, covered, invalid, sealed


@aibom_app.command("generate")
def aibom_generate_cmd(
    capsule_dir: Annotated[
        Optional[Path],
        typer.Argument(
            help="A single capsule directory to generate an AIBOM for. "
            "Omit and use --all to batch-process every capsule.",
        ),
    ] = None,
    all_capsules: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Generate aibom.json for every capsule under --capsules-dir "
            "that doesn't already have one (per-deployment automation).",
        ),
    ] = False,
    capsules_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--capsules-dir",
            help="Directory of capsules for --all. "
            "Default: $NOVAFABRIC_CAPSULE_DIR or $NOVAFABRIC_HOME/capsules.",
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Regenerate aibom.json even if one already exists.",
        ),
    ] = False,
    citations: Annotated[
        bool,
        typer.Option(
            "--citations",
            help="NF-056: bind each model/dataset component to its source capsule/evidence "
            "digest (+ ADR-0097 inclusion proof when present). Default off (byte-stable).",
        ),
    ] = False,
    tlp: Annotated[
        Optional[str],
        typer.Option(
            "--tlp",
            help="NF-056: TLP 2.0 distribution marker "
            "(TLP:CLEAR|GREEN|AMBER|AMBER+STRICT|RED). Default: none.",
        ),
    ] = None,
    model_card: Annotated[
        Optional[str],
        typer.Option(
            "--model-card",
            help="NF-056: add a model-card externalReference to each model component. "
            "'auto' derives a registry URI; or pass an explicit path/URI. Default: none.",
        ),
    ] = None,
    include_datasets: Annotated[
        bool,
        typer.Option(
            "--include-datasets/--no-include-datasets",
            help="Emit type:data components for the datasets the run recorded (default on).",
        ),
    ] = True,
) -> None:
    """Generate CycloneDX 1.7 AI-BOM(s) for one or all capsules.

    Per-deployment automation for EU CRA SBOM duties (they apply from 2027-12-11):
    refresh the AI-SBOM across a whole capsule store in one pass instead of
    invoking ``nova export-aibom`` per capsule.

    With --all, a folder that holds capsule records or a seal and no
    capsule.yaml, or cannot be read, is named and counted as failed (exit 1);
    the other capsules are still written. A capture that still runs is named
    and does not change the exit code.

    Datasets come from assets.jsonl and lineage.jsonl, as `nova export-aibom` reads
    them; --no-include-datasets leaves them out.

    Scope: single capsule (positional) or batch (--all).

    \b
    Examples:
      # One capsule
      nova aibom generate path/to/my-capsule/

      # Every capsule missing an aibom.json
      nova aibom generate --all

      # Refresh all (overwrite existing)
      nova aibom generate --all --force
    """
    require_local_path(capsules_dir, "--capsules-dir")
    from novafabric.compliance.export.aibom import TLP_MARKERS, AIBOMExporter

    if not all_capsules and capsule_dir is None:
        console.print(
            "[red]✗[/red] Provide a capsule directory or use [bold]--all[/bold]."
        )
        raise typer.Exit(code=2)

    if tlp is not None and tlp not in TLP_MARKERS:
        console.print(
            f"[red]✗[/red] Invalid --tlp {safe(repr(tlp))}; "
            f"expected one of {safe(sorted(TLP_MARKERS))}."
        )
        raise typer.Exit(code=2)

    exporter = AIBOMExporter()
    # As given: both are resolved below, and holds beside a linked store count.
    stores = tuple(
        given
        for given in (capsules_dir, capsule_dir.absolute().parent if capsule_dir else None)
        if given is not None
    )

    def _generate_one(cap: Path) -> bool:
        """Return True if an AIBOM was written, False if skipped."""
        out_path = cap / _AIBOM_FILENAME
        if out_path.exists() and not force:
            return False
        outside = nova_command(
            "nova export-aibom", cap, options=[("--output", gap("path outside the capsule"))]
        )
        reason = sealed_default_refusal(
            cap,
            _AIBOM_FILENAME,
            instead=f"Export it outside the capsule: {outside}.",
        )
        if reason is not None:
            raise typer.BadParameter(reason, param_hint="'CAPSULE_DIR'")
        reason = held_output_reason(
            out_path,
            capsule=cap,
            stores=stores,
            instead=f"Export it outside the capsule: {outside}.",
        )
        if reason is not None:
            raise _HeldError(reason, param_hint="'CAPSULE_DIR'")
        doc = exporter.build_aibom(
            cap,
            citations=citations,
            tlp=tlp,
            model_card_ref=model_card,
            include_datasets=include_datasets,
        )
        echo_skipped_lines(cap, doc.left_out, "the AI-SBOM")
        echo_components_left_out(cap, doc.datasets_left_out, doc.components_left_out)
        exporter.export_json(doc, out_path, chosen=False)
        return True

    if all_capsules:
        resolved_dir = (capsules_dir or default_capsule_dir()).resolve()
        if not resolved_dir.is_dir():
            console.print(f"[red]✗[/red] Capsules directory not found: {safe(resolved_dir)}")
            raise typer.Exit(code=1)
        written = 0
        skipped = 0
        sealed = 0
        failed = 0
        # Never a linked entry: it would read, and write aibom.json, outside the store.
        # A manifest of any kind counts, so that capsule_problem or the read names one
        # that is a link or a special file instead of the run dropping out of the batch.
        for entry in sorted(resolved_dir.iterdir()):
            if (
                entry.is_symlink()
                or not entry.is_dir()
                or not os.path.lexists(entry / "capsule.yaml")
            ):
                continue
            try:
                with capsule_roots_held(entry):
                    problem = capsule_problem(entry, "nova aibom generate", seal_checked=True)
                    if problem is not None:
                        failed += 1
                        console.print(f"[yellow]⚠[/yellow] {safe(problem)}")
                        continue
                    if _generate_one(entry):
                        written += 1
                    else:
                        skipped += 1
            except _HeldError as exc:
                failed += 1
                console.print(f"[yellow]⚠[/yellow] {safe(entry.name)}: {safe(exc.message)}")
            except typer.BadParameter:
                sealed += 1
                console.print(f"[yellow]⚠[/yellow] {safe(entry.name)}: sealed, not written")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                console.print(f"[yellow]⚠[/yellow] {safe(entry.name)}: {safe(exc)}")
        for name, reason in folders_without_manifest(resolved_dir).items():
            failed += reason != RUNNING
            console.print(
                f"[yellow]⚠[/yellow] {safe(left_out_message(name, reason))}", soft_wrap=True
            )
        console.print(
            f"[green]✓[/green] AI-SBOM generate: "
            f"{safe(written)} written, {safe(skipped)} skipped (already present), "
            f"{safe(sealed)} sealed (not written), {safe(failed)} failed."
        )
        if linked := _count_linked_capsules(resolved_dir):
            console.print(f"[dim]{safe(linked)} linked capsule(s) not followed.[/dim]")
        if sealed:
            console.print(
                "[dim]A sealed capsule takes no new file. Export its AI-BOM outside it: "
                f"{safe(_EXPORT_OUTSIDE)}.[/dim]",
                soft_wrap=True,
            )
        if failed or sealed:
            raise typer.Exit(code=1)
        return

    # Single capsule path.
    cap = capsule_dir.resolve()  # type: ignore[union-attr]
    if not (cap / "capsule.yaml").exists():
        console.print(f"[red]✗[/red] Not a valid capsule directory: {safe(cap)}")
        raise typer.Exit(code=1)
    require_readable_capsule(cap, "nova aibom generate", seal_checked=True)
    try:
        wrote = _generate_one(cap)
    except typer.BadParameter:
        raise
    except Exception as exc:
        console.print(f"[red]✗[/red] AI-SBOM generation failed: {safe(exc)}")
        raise typer.Exit(code=1) from exc
    if wrote:
        console.print(f"[green]✓[/green] AI-SBOM written: {safe(cap / _AIBOM_FILENAME)}")
    else:
        console.print(
            f"[dim]AI-SBOM already exists at {safe(cap / _AIBOM_FILENAME)} "
            "(use --force to regenerate).[/dim]"
        )


@aibom_app.command("status")
def aibom_status_cmd(
    capsules_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--capsules-dir",
            help=(
                "Directory containing capsules. "
                "Default: $NOVAFABRIC_CAPSULE_DIR or $NOVAFABRIC_HOME/capsules."
            ),
        ),
    ] = None,
) -> None:
    """Show how many capsules have a valid aibom.json.

    Reports how many capsules in a capsule store carry a valid aibom.json, the
    AI component metadata you can use as an input to EU Cyber Resilience Act SBOM
    work (duties apply from 2027-12-11). Coverage is not a compliance verdict.
    A capsule counts as covered only when its aibom.json
    passes the `nova aibom validate` check; an empty, corrupt or schema-invalid
    one is reported as invalid and is not coverage. A sealed capsule without
    one is counted as sealed, not as missing. A --capsules-dir that is not a
    directory exits 1.

    Scope: one capsule store (every capsule directly under --capsules-dir).
    Linked capsule directories are not followed; their number is printed.

    \b
    Examples:
      nova aibom status
      nova aibom status --capsules-dir ~/novafabric-data/capsules
    """
    require_local_path(capsules_dir, "--capsules-dir")
    if capsules_dir is not None and not capsules_dir.is_dir():
        console.print(f"[red]✗[/red] Capsules directory not found: {safe(capsules_dir)}")
        raise typer.Exit(code=1)
    resolved_dir = (capsules_dir or default_capsule_dir()).resolve()
    total, covered, invalid, sealed = _count_capsule_coverage(resolved_dir)
    missing = total - covered - invalid - sealed
    lost = folders_without_manifest(resolved_dir) if resolved_dir.is_dir() else {}
    # A capsule of this store that no AIBOM can be counted for; a running one is not yet one.
    uncounted = sum(reason != RUNNING for reason in lost.values())
    total += uncounted

    if total == 0:
        coverage_str = "[dim]no capsules found[/dim]"
    elif covered == total:
        coverage_str = f"[green]{covered}/{total} (complete)[/green]"
    else:
        gaps = []
        if missing:
            gaps.append(f"{missing} capsule(s) missing AIBOM")
        if sealed:
            gaps.append(f"{sealed} sealed (AIBOM must be written outside)")
        if invalid:
            gaps.append(f"{invalid} invalid AIBOM(s), not counted")
        if uncounted:
            gaps.append(f"{uncounted} left out (no capsule.yaml or unreadable)")
        coverage_str = f"[yellow]{covered}/{total} — {', '.join(gaps)}[/yellow]"

    table = Table(title="AI-SBOM coverage", show_header=False)
    table.add_column("Key", style="bold")
    table.add_column("Value")
    table.add_row("Regulation", _REGULATION)
    table.add_row("CRA SBOM duties apply from", f"[bold red]{_CRA_DEADLINE}[/bold red]")
    table.add_row("Export format", _SPEC_VERSION)
    table.add_row("Capsule directory", safe(resolved_dir))
    table.add_row("AIBOM coverage", coverage_str)
    console.print(table)

    linked = _count_linked_capsules(resolved_dir)
    if linked:
        console.print(f"[dim]{safe(linked)} linked capsule directories not counted.[/dim]")
    for name, reason in lost.items():
        console.print(
            f"[yellow]⚠[/yellow] {safe(left_out_message(name, reason))}", soft_wrap=True
        )
    if missing:
        console.print(
            "\n[dim]Run [bold]nova aibom generate <capsule_dir>[/bold] for each missing "
            "capsule.[/dim]"
        )
    if sealed:
        console.print(
            "[dim]A sealed capsule takes no new file: export its AI-BOM with "
            f"[bold]{safe(_EXPORT_OUTSIDE)}[/bold]. This count "
            "does not read files outside capsules.[/dim]"
        )
    if invalid:
        why = nova_command("nova aibom validate", gap("capsule_dir", f"/{_AIBOM_FILENAME}"))
        replace = nova_command("nova aibom generate", gap("capsule_dir"), options=["--force"])
        console.print(
            f"[dim]See why with [bold]{safe(why)}[/bold]; replace it with "
            f"[bold]{safe(replace)}[/bold].[/dim]"
        )


def aibom_validate_record(
    payload: dict[str, Any], *, check: Callable[[], None] = lambda: None
) -> dict[str, Any]:
    """What ``nova aibom validate --json`` prints for the AI-BOM *payload*."""
    from novafabric.compliance.export.aibom import AIBOMExporter

    errors = AIBOMExporter.validate(payload, check=check)
    return {"valid": not errors, "errors": errors}


@aibom_app.command("validate")
def aibom_validate_cmd(
    bom_file: Annotated[
        Path,
        typer.Argument(help="Path to a CycloneDX 1.7 AI-BOM JSON file to validate."),
    ],
    as_json: Annotated[
        bool, typer.Option("--json", help="Emit the validation result as JSON.")
    ] = False,
) -> None:
    """Validate a CycloneDX 1.7 ML-BOM (NF-056 structural + NovaFabric-binding check).

    Checks the required CycloneDX 1.7 fields (specVersion, bomFormat, serialNumber),
    TLP marker validity, and per-component binding (name/bom-ref/hash-alg/citation
    digest). Exits ``0`` if the BOM passes, ``1`` on validation errors, ``2`` on a
    missing/malformed file.

    Scope: single BOM file.

    \b
    Examples:
      nova aibom validate path/to/aibom.json
    """
    import json as _json

    if not bom_file.is_file():
        console.print(f"[red]✗[/red] Not a file: {safe(bom_file)}")
        raise typer.Exit(code=2)
    try:
        payload = _json.loads(bom_file.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        console.print(f"[red]✗[/red] Could not parse BOM JSON: {safe(exc)}")
        raise typer.Exit(code=2) from exc
    if not isinstance(payload, dict):
        console.print("[red]✗[/red] BOM must be a JSON object.")
        raise typer.Exit(code=2)

    record = aibom_validate_record(payload)
    errors = record["errors"]
    if as_json:
        emit_json(_json.dumps(record))
    elif errors:
        console.print(f"[red]✗[/red] {len(errors)} validation error(s):")
        for err in errors:
            console.print(f"  [red]•[/red] {safe(err)}")
    else:
        console.print(f"[green]✓[/green] Valid CycloneDX 1.7 AI-BOM: {safe(bom_file)}")
    if errors:
        raise typer.Exit(code=1)
