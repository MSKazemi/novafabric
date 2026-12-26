"""nova model chain show|verify — checkpoint ancestry of a capsule's model (ADR-0152 NF-202).

Read-only and experimental. Reads ``facets.model_provenance`` from a capsule's ``capsule.yaml``
and walks its ``checkpoint_chain`` (see :mod:`novafabric.provenance.chain_report`). Nothing is
written to the capsule.

``verify`` exit codes: 0 — intact (the walk passes and the recorded chain head matches);
2 — the capsule, its manifest or the facet cannot be read or is malformed; 3 — nothing to fail,
but not intact either: no facet or no chain (``absent``), or no recorded head (``unbound``,
so a truncated chain would look complete); 4 — at least one finding. ``show`` exits 0 whenever
the facet can be read.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated, Any

import typer

from novafabric._capsule_fs import MAX_CAPSULE_MANIFEST_BYTES

if TYPE_CHECKING:
    from novafabric.provenance.chain_report import ModelChainReport

model_app = typer.Typer(
    help="Model training-provenance lineage (ADR-0152, experimental).",
    no_args_is_help=True,
)
chain_app = typer.Typer(
    help="Checkpoint ancestry recorded in a capsule's model-provenance facet (NF-202).",
    no_args_is_help=True,
)
model_app.add_typer(chain_app, name="chain")

_MANIFEST_NAME = "capsule.yaml"
#: A manifest is metadata; anything larger is refused before parsing.
MAX_MANIFEST_BYTES = MAX_CAPSULE_MANIFEST_BYTES

EXIT_NOT_INTACT = 3
EXIT_FINDINGS = 4

CapsuleOpt = Annotated[
    str,
    typer.Option(
        "--capsule",
        help="Capsule directory, or a bare run id under the capsule store.",
    ),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Emit the report as JSON.")]


def _fail(message: str) -> typer.Exit:
    typer.echo(f"Error: {message}", err=True)
    return typer.Exit(2)


def _printable(text: str) -> str:
    """Escape control characters so a capsule-supplied string cannot drive the terminal."""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)


def _load_manifest(capsule: str) -> dict[str, Any]:
    import yaml

    from novafabric import _bounded_yaml  # noqa: PLC0415
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref

    try:
        capsule_dir = resolve_capsule_ref(capsule)
    except CapsuleRefError as exc:
        raise _fail(str(exc)) from exc
    from novafabric._capsule_fs import (  # noqa: PLC0415
        CapsuleEntryError,
        CapsuleLinkError,
        read_capsule_file,
    )

    try:
        raw = read_capsule_file(
            capsule_dir, _MANIFEST_NAME, limit=MAX_MANIFEST_BYTES + 1, operation="nova model"
        )
    except CapsuleLinkError as exc:
        raise _fail(f"{_MANIFEST_NAME} is a symbolic link; refusing to follow it") from exc
    except CapsuleEntryError as exc:
        raise _fail(f"could not read {_MANIFEST_NAME}: {exc}") from exc
    except OSError as exc:
        raise _fail(f"could not read {_MANIFEST_NAME}: {exc.strerror or exc}") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise _fail(f"{_MANIFEST_NAME} exceeds the {MAX_MANIFEST_BYTES}-byte cap")
    try:
        manifest = _bounded_yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise _fail(f"could not parse {_MANIFEST_NAME}") from exc
    if not isinstance(manifest, dict):
        raise _fail(f"{_MANIFEST_NAME} is not a mapping")
    return manifest


def chain_report_of(manifest: dict[str, Any]) -> ModelChainReport:
    """The chain report of a parsed manifest; ``ValueError`` if its facet is malformed."""
    from novafabric.provenance.chain_report import chain_report
    from novafabric.provenance.model_provenance import (
        ModelProvenanceError,
        facet_from_capsule,
    )

    try:
        facet = facet_from_capsule(manifest)
    except (ValueError, TypeError, ModelProvenanceError) as exc:
        raise ValueError("facets.model_provenance is malformed") from exc
    return chain_report(facet)


def _report(capsule: str) -> ModelChainReport:
    manifest = _load_manifest(capsule)
    try:
        return chain_report_of(manifest)
    except ValueError as exc:
        raise _fail(str(exc)) from exc


def chain_report_record(report: ModelChainReport) -> dict[str, Any]:
    """The report as ``--json`` prints it."""
    return report.model_dump(mode="json", exclude_none=False)


def _emit_json(report: ModelChainReport) -> None:
    typer.echo(json.dumps(chain_report_record(report), indent=2))


def _emit_header(report: ModelChainReport) -> None:
    model = _printable(report.model_id) if report.model_id is not None else "-"
    typer.echo(f"Model: {model}")
    typer.echo(f"Chain: {report.status} ({report.hops} hops)")


def _head_line(report: ModelChainReport) -> str:
    if report.head_recorded is None:
        return "no checkpoint_chain_head recorded; truncation is not detectable"
    if any(f.code == "head_mismatch" for f in report.findings):
        return "does not match the recorded checkpoint_chain_head"
    if report.head_checked:
        return "matches the recorded checkpoint_chain_head"
    return "recorded, not checked"


@chain_app.command("show")
def chain_show_cmd(capsule: CapsuleOpt, json_out: JsonOpt = False) -> None:
    """Print the checkpoint ancestry recorded in a capsule, hop by hop.

    \b
    Examples:
      nova model chain show --capsule runs/01HX.../
      nova model chain show --capsule runs/01HX.../ --json
    """
    report = _report(capsule)
    if json_out:
        _emit_json(report)
        return
    _emit_header(report)
    for hop in report.chain:
        parents = ", ".join(hop.parents) if hop.parents else "none (root)"
        typer.echo(
            f"  [{hop.position}] {hop.stage} {_printable(hop.checkpoint_id)} "
            f"{hop.checkpoint_digest}"
        )
        typer.echo(f"      parents: {parents}")
    if not report.chain:
        typer.echo("  no checkpoint chain recorded")
    typer.echo(report.boundary_line)


@chain_app.command("verify")
def chain_verify_cmd(capsule: CapsuleOpt, json_out: JsonOpt = False) -> None:
    """Walk a capsule's checkpoint ancestry and check its recorded head.

    Exit 0 intact, 3 absent or unbound (no recorded head), 4 a finding, 2 unreadable.

    \b
    Examples:
      nova model chain verify --capsule runs/01HX.../
      nova model chain verify --capsule runs/01HX.../ --json
    """
    report = _report(capsule)
    if json_out:
        _emit_json(report)
    else:
        _emit_header(report)
        typer.echo(f"Head: {_head_line(report)}")
        typer.echo(
            "Fingerprint: "
            + ("pinned" if report.fingerprint_pinned else "not pinned")
            + (f", replay {report.fingerprint_status}" if report.fingerprint_status else "")
        )
        for finding in report.findings:
            typer.echo(f"  {finding.code}: {finding.detail}")
        for item in report.not_checked:
            typer.echo(f"Not checked: {item}")
        typer.echo(report.boundary_line)

    if report.status == "broken":
        raise typer.Exit(EXIT_FINDINGS)
    if report.status in ("absent", "unbound"):
        raise typer.Exit(EXIT_NOT_INTACT)
