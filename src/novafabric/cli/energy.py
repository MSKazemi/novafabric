"""`nova energy` — Energy-Anchored Action Receipts CLI (ADR-0093).

Subcommands:

- ``probe``   — report which energy counters are readable on this host.
- ``attest``  — produce ``energy-receipts.jsonl`` for a captured capsule.
- ``verify``  — re-check receipt integrity + conservation; forgery-guard exit codes.
- ``report``  — tabulate the receipts in a capsule.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from novafabric._capsule_fs import CapsuleEntryError
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli._capsule_check import require_readable_capsule, warn_skipped_lines
from novafabric.cli._sealed_output import refuse_default_in_sealed_capsule
from novafabric.energy._attribution import (
    EnergySamplesError,
    attest_capsule,
    job_receipts,
    load_receipts_strict,
    write_receipts,
)
from novafabric.energy._conservation import compute_conservation
from novafabric.energy._readers import probe_counters
from novafabric.energy._receipt import EnergyReceipt
from novafabric.energy._seal import receipt_integrity_errors

app = typer.Typer(
    help="Energy-Anchored Action Receipts (ADR-0093). Measured-or-declared-unknown, "
    "never fabricated.",
    no_args_is_help=True,
)

# verify exit codes (mirror the seal verifier's structured taxonomy)
_EXIT_OK = 0
_EXIT_INTEGRITY = 3
_EXIT_DIVERGED = 4
#: The capsule files ``attest`` reads its actions and samples from.
_ATTEST_STREAMS = ("model-calls.jsonl", "tool-calls.jsonl", "energy-samples.jsonl")

_RaplBase = Annotated[
    Path | None,
    typer.Option(
        help="RAPL sysfs base to read (default: /sys/class/powercap; for testing/non-Linux)."
    ),
]


@app.command()
def probe(rapl_base: _RaplBase = None) -> None:
    """Report which energy counters this host can actually read."""
    base = rapl_base or Path("/sys/class/powercap")
    counters = probe_counters(rapl_base=base)
    if counters:
        names = ", ".join(c.value for c in counters)
        typer.echo(f"readable energy counters: {names}")
    else:
        typer.echo(
            "readable energy counters: none — per-action energy is unavailable on "
            "this host (receipts will be honestly marked 'unavailable')."
        )


@app.command()
def attest(
    capsule_dir: Annotated[Path, typer.Argument(help="Run Capsule directory.")],
    node_id: Annotated[
        str | None,
        typer.Option(help="Node id recorded in each receipt (default: this host's name)."),
    ] = None,
    rapl_base: _RaplBase = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "File to write the receipts to (default: "
                "<capsule_dir>/energy-receipts.jsonl; a sealed capsule needs a "
                "path outside it)."
            ),
        ),
    ] = None,
) -> None:
    """Write energy receipts for every action in the capsule.

    Job-level receipts already in the capsule (the SLURM runner's) are kept.
    A sealed capsule takes no new file: give --output a path outside it.
    A capsule whose seal was removed or does not verify is refused (exit 2).
    ``energy verify`` and ``energy report`` read only the file in the capsule.
    """
    if not capsule_dir.is_dir():
        typer.echo(f"error: not a capsule directory: {capsule_dir}", err=True)
        raise typer.Exit(code=2)
    require_readable_capsule(
        capsule_dir,
        "nova energy attest",
        code=2,
        records=_ATTEST_STREAMS,
        seal_checked=True,
    )
    from novafabric.compliance.export._seal_guard import sealed_view  # noqa: PLC0415

    # Receipts are statements about the run: none over a seal that was removed or fails,
    # and none from a file the seal does not cover, which a note then names.
    with sealed_view(capsule_dir) as view:
        _attest(capsule_dir, view, node_id=node_id, rapl_base=rapl_base, output=output)


def _attest(
    capsule_dir: Path,
    view: Path,
    *,
    node_id: str | None,
    rapl_base: Path | None,
    output: Path | None,
) -> None:
    """Write the receipts of *view*, which is what the seal of *capsule_dir* covers of it."""
    if output is None:  # a named --output is checked for every command
        refuse_default_in_sealed_capsule(capsule_dir, "energy-receipts.jsonl")
    base = rapl_base or Path("/sys/class/powercap")
    try:
        receipts = attest_capsule(view, rapl_base=base, node_id=node_id)
    except EnergySamplesError as exc:
        typer.echo(f"error: {exc}; no receipts written", err=True)
        raise typer.Exit(code=2) from exc
    warn_skipped_lines(view, _ATTEST_STREAMS, "the energy receipts")
    try:
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
        path = write_receipts(capsule_dir, [*job_receipts(view), *receipts], output=output)
    except SealedCapsuleError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ValueError as exc:
        # An existing file that cannot be read may hold a measurement: keep it.
        typer.echo(
            f"error: energy-receipts.jsonl cannot be read, left unchanged: {exc}", err=True
        )
        raise typer.Exit(code=2) from exc
    except CapsuleEntryError as exc:
        # A link (or FIFO) planted at the receipts path: refuse, never write through.
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"wrote {len(receipts)} energy receipt(s) to {path}")


def _read_all_receipts(
    capsule_dir: Path, command: str, *, deciding: bool = False
) -> tuple[list[EnergyReceipt], bool]:
    """The capsule's receipts for ``verify`` and ``report``; exits when any is unreadable.

    The second is False when the capsule's seal does not verify or could not be checked,
    which stderr then says.
    """
    if not capsule_dir.is_dir():
        typer.echo(f"error: not a capsule directory: {capsule_dir}", err=True)
        raise typer.Exit(code=2)
    sound = require_readable_capsule(
        capsule_dir, command, code=2, records=("energy-receipts.jsonl",), deciding=deciding
    )
    try:
        return load_receipts_strict(capsule_dir), sound
    except (ValueError, CapsuleEntryError) as exc:
        # A line cut short or edited out of shape is an integrity failure.
        typer.echo(f"FAIL: receipt does not conform to the EnergyReceipt schema: {exc}")
        raise typer.Exit(_EXIT_INTEGRITY) from exc


@app.command()
def verify(
    capsule_dir: Annotated[Path, typer.Argument(help="Run Capsule directory.")],
) -> None:
    """Verify receipt integrity + energy conservation (forgery-guard exit codes).

    Every non-blank line of energy-receipts.jsonl must be a readable receipt, or
    the check fails (exit 3). A seal that does not verify, or could not be checked,
    fails it too. A path that is not a directory exits 2.
    """
    receipts, sound = _read_all_receipts(capsule_dir, "nova energy verify", deciding=True)
    if not sound:
        typer.echo("FAIL: the capsule's seal was not verified; its receipts are not checked")
        raise typer.Exit(_EXIT_INTEGRITY)
    if not receipts:
        typer.echo("no energy-receipts.jsonl found")
        raise typer.Exit(_EXIT_OK)

    failed = 0
    for receipt in receipts:
        errors = receipt_integrity_errors(receipt)
        if errors:
            failed += 1
            for err in errors:
                typer.echo(f"  [{receipt.receipt_id}] {err}")
    if failed:
        typer.echo(f"FAIL: {failed}/{len(receipts)} receipt(s) failed integrity")
        raise typer.Exit(_EXIT_INTEGRITY)

    run_id = receipts[0].run_id
    conservation = compute_conservation(receipts, run_id=run_id)
    typer.echo(
        f"OK: {len(receipts)} receipt(s) consistent; "
        f"conservation status={conservation.status}"
    )
    if conservation.status == "diverged":
        raise typer.Exit(_EXIT_DIVERGED)


@app.command()
def report(
    capsule_dir: Annotated[Path, typer.Argument(help="Run Capsule directory.")],
    output_format: Annotated[
        str, typer.Option("--format", help="table | json")
    ] = "table",
) -> None:
    """Tabulate the energy receipts in a capsule.

    Exits 3 when a line cannot be read, so the listing is never partial.
    """
    receipts, _ = _read_all_receipts(capsule_dir, "nova energy report")
    if output_format == "json":
        typer.echo(json.dumps([r.to_record() for r in receipts], indent=2))
        return
    typer.echo(f"{'action':<14}{'source':<22}{'confidence':<12}{'joules':>12}")
    for r in receipts:
        joules = "-" if r.measured_joules is None else f"{r.measured_joules:.3f}"
        typer.echo(
            f"{r.action_ref.kind.value:<14}{r.measurement_source.value:<22}"
            f"{r.confidence.value:<12}{joules:>12}"
        )
    typer.echo(f"total: {len(receipts)} receipt(s)")


__all__ = ["app"]
