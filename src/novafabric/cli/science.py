# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""``nova science`` — agentic-science provenance evidence (ADR-0164, experimental).

P2 ships the ``receipt`` sub-group (NF-323); P3 ships ``lab show|verify``
(NF-322) and ``instrument show`` (NF-329). Every output carries the
in-mission-boundary line: NovaFabric records what would have to match to re-run a
computation and what a lab *declared*; it never re-executes a computation,
dispatches to a lab, or reads instrument telemetry.

**Exit codes.** ``0`` the command did its job. ``1`` ``verify`` found a receipt
that does not re-derive its root, misreports its incompleteness, is malformed,
or is absent — or ``--strict`` and the receipt is incomplete; ``lab verify``
found an unresolved instrument, a calibration after the experiment, a digest
that does not re-derive, or a malformed / absent block; ``show`` found a
malformed block. ``2`` usage or input error (no such capsule, malformed digest).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from rich.console import Console

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_manifest_member
from novafabric.capsule._manifest_write import FORCE_UNSEAL_FLAG, FORCE_UNSEAL_HELP
from novafabric.cli._markup import safe as escape

app = typer.Typer(
    name="science",
    help=(
        "Agentic-science provenance: reproducibility receipt, lab experiment and "
        "instrument provenance (experimental, ADR-0164 NF-322/323/329). Record-only — "
        "never re-executes, never controls a lab, never reads telemetry."
    ),
    no_args_is_help=True,
)
receipt_app = typer.Typer(
    name="receipt",
    help="Computational-reproducibility receipt (NF-323): build and verify, record-only.",
    no_args_is_help=True,
)
app.add_typer(receipt_app, name="receipt")
lab_app = typer.Typer(
    name="lab",
    help="Declared lab-experiment provenance (NF-322): show and verify, record-only.",
    no_args_is_help=True,
)
app.add_typer(lab_app, name="lab")
instrument_app = typer.Typer(
    name="instrument",
    help="Declared instrument / calibration provenance (NF-329): show, record-only.",
    no_args_is_help=True,
)
app.add_typer(instrument_app, name="instrument")

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

_MANIFEST_NAME = "capsule.yaml"
_DETERMINISM = ("bitwise", "statistical", "nondeterministic", "undeclared")


def _capsule_dir(ref: str) -> Path:
    """Resolve a capsule path or run id, exiting 2 when neither matches."""
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref

    try:
        return resolve_capsule_ref(ref)
    except CapsuleRefError as exc:
        err_console.print(f"[red]{escape(exc)}[/red]")
        raise typer.Exit(2) from exc


def _write_manifest(capsule_dir: Path, updated: dict[str, Any], *, force_unseal: bool) -> None:
    """Atomically replace capsule.yaml; exit 2 for a held capsule, or a sealed one unless forced."""
    from novafabric.capsule._manifest_write import ManifestWriteError
    from novafabric.cli._capsule_rewrite import rewrite_manifest

    text = yaml.safe_dump(updated, sort_keys=False)
    try:
        rewrite_manifest(
            capsule_dir, text, force_unseal=force_unseal, command="nova science receipt build"
        )
    except ManifestWriteError as exc:
        err_console.print(f"[red]Refusing --write:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(2) from exc


def _read_manifest(capsule_dir: Path) -> dict[str, Any]:
    path = capsule_dir / _MANIFEST_NAME
    try:
        data = _bounded_yaml.safe_load(
            read_capsule_manifest_member(path, operation="nova science")
        )
    except (OSError, yaml.YAMLError, CapsuleEntryError) as exc:
        err_console.print(f"[red]Could not read {escape(_MANIFEST_NAME)}:[/red] {escape(exc)}")
        raise typer.Exit(2) from exc
    if not isinstance(data, dict):
        err_console.print(f"[red]{escape(_MANIFEST_NAME)} is not a mapping.[/red]")
        raise typer.Exit(2)
    return data


def _determinism_line(determinism_class: str) -> str:
    """``determinism_class: <class>``, labelled as the operator's declaration when there is one."""
    from novafabric.science.reproducibility import DETERMINISM_DECLARED_NOTE

    if determinism_class == "undeclared":
        return f"determinism_class: {determinism_class}"
    return f"determinism_class: {determinism_class} ({DETERMINISM_DECLARED_NOTE})"


def _boundary() -> None:
    from novafabric.science.reproducibility import IN_MISSION_BOUNDARY

    console.print(f"[dim]{escape(IN_MISSION_BOUNDARY)}[/dim]", soft_wrap=True)


@receipt_app.command("build")
def receipt_build(
    capsule: Annotated[str, typer.Option("--capsule", help="Capsule directory or run id.")],
    env: Annotated[
        str | None,
        typer.Option("--env", help="Environment digest (container/lockfile), sha256:<hex>."),
    ] = None,
    data: Annotated[
        str | None,
        typer.Option("--data", help="Input-data digest, sha256:<hex> (never the data)."),
    ] = None,
    code: Annotated[str | None, typer.Option("--code", help="Code digest, sha256:<hex>.")] = None,
    workflow: Annotated[
        str | None,
        typer.Option("--workflow", help="Optional workflow (RO-Crate run) digest, sha256:<hex>."),
    ] = None,
    seed: Annotated[
        list[int] | None,
        typer.Option("--seed", help="RNG seed; repeat for an ordered seed list."),
    ] = None,
    determinism: Annotated[
        str,
        typer.Option(
            "--determinism",
            help=(
                "Determinism class, declared by the operator and not measured: "
                "bitwise|statistical|nondeterministic|undeclared."
            ),
        ),
    ] = "undeclared",
    write: Annotated[
        bool, typer.Option("--write", help="Persist the receipt into capsule.yaml.")
    ] = False,
    force_unseal: Annotated[bool, typer.Option(FORCE_UNSEAL_FLAG, help=FORCE_UNSEAL_HELP)] = False,
    json_out: Annotated[bool, typer.Option("--json", help="Emit the receipt as JSON.")] = False,
) -> None:
    """Build a reproducibility receipt (NF-323) — record-only, never re-executes.

    Binds every supplied digest and seed under one ``bound_root`` (plus the
    capsule's sealed science root when the facet records one). Components not
    supplied are named in ``receipt_incomplete`` — never fabricated. The determinism
    class is what the operator declares with ``--determinism``: it is not measured,
    and a verified receipt does not show the run reproduces.

    ``--write`` replaces capsule.yaml atomically. A NovaSeal-sealed capsule is
    refused (exit 2) unless ``--force-unseal`` is passed — the seal then no
    longer verifies and must be re-issued. A symlinked capsule.yaml is refused.
    With no digest, seed or declared determinism class there is nothing to
    record: capsule.yaml is left unchanged and the command says so (exit 0).

    \b
    Examples:
      nova science receipt build --capsule run_1 --env sha256:<hex> --seed 1337
      nova science receipt build --capsule run_1 --code sha256:<hex> --write
    """
    from novafabric.science.provenance import ScienceProvenanceError, facet_from_capsule
    from novafabric.science.reproducibility import attach_receipt, build_receipt

    if determinism not in _DETERMINISM:
        err_console.print(
            f"[red]--determinism must be one of "
            f"{escape(', '.join(_DETERMINISM))}[/red]"
        )
        raise typer.Exit(2)
    capsule_dir = _capsule_dir(capsule)
    manifest = _read_manifest(capsule_dir)
    try:
        facet = facet_from_capsule(manifest)
        receipt = build_receipt(
            environment_digest=env,
            seeds=seed or [],
            data_digest=data,
            code_digest=code,
            workflow_digest=workflow,
            determinism_class=determinism,  # type: ignore[arg-type]
            capsule_root=facet.bound_root if facet is not None else None,
        )
    except ScienceProvenanceError as exc:
        err_console.print(f"[red]Invalid receipt input:[/red] {escape(exc)}")
        raise typer.Exit(2) from exc

    # attach_receipt() leaves the manifest unchanged for a receipt with no material.
    persist = write and receipt.has_material
    if persist:
        _write_manifest(capsule_dir, attach_receipt(manifest, receipt), force_unseal=force_unseal)
    nothing_recorded = (
        f"Nothing to record: no digest, seed or determinism class was given. "
        f"{_MANIFEST_NAME} was not written."
    )

    body = receipt.model_dump(mode="json", exclude_none=True)
    if json_out:
        if write and not persist:
            err_console.print(nothing_recorded, soft_wrap=True)
        print(json.dumps(body, indent=2, sort_keys=True))
        raise typer.Exit(0)
    console.print(f"bound_root: {escape(receipt.bound_root)}")
    console.print(_determinism_line(receipt.determinism_class))
    console.print(f"receipt_incomplete: {escape(receipt.receipt_incomplete or '[]')}")
    if persist:
        console.print(
            f"[green]Wrote[/green] facets.science_provenance.reproducibility_receipt "
            f"to {escape(_MANIFEST_NAME)}"
        )
    elif write:
        console.print(nothing_recorded, soft_wrap=True)
    else:
        console.print("[dim]Not written. Pass --write to persist.[/dim]")
    _boundary()


def receipt_verification_of(manifest: dict[str, Any]) -> Any:
    """What ``receipt verify`` checks for *manifest*; ``None`` when no receipt is recorded.

    Raises ``pydantic.ValidationError`` or ``ScienceProvenanceError`` for a
    block that is present and malformed.
    """
    from novafabric.science.reproducibility import (
        check_receipt_block,
        receipt_from_capsule,
        science_root_from_capsule,
        verify_receipt,
    )

    check_receipt_block(manifest)
    receipt = receipt_from_capsule(manifest)
    if receipt is None:
        return None
    return verify_receipt(receipt, science_root=science_root_from_capsule(manifest))


def receipt_verify_record(result: Any) -> dict[str, Any]:
    """The record ``receipt verify --json`` prints for *result*."""
    if result is None:
        return {"reproducibility_receipt": None}
    record: dict[str, Any] = result.model_dump(mode="json")
    return record


@receipt_app.command("verify")
def receipt_verify(
    capsule: Annotated[str, typer.Option("--capsule", help="Capsule directory or run id.")],
    strict: Annotated[
        bool,
        typer.Option("--strict", help="Also exit 1 when the receipt is incomplete."),
    ] = False,
    json_out: Annotated[
        bool, typer.Option("--json", help="Emit the verification as JSON.")
    ] = False,
) -> None:
    """Offline-verify a capsule's reproducibility receipt (NF-323).

    Recomputes ``bound_root`` from the recorded components and checks that
    ``receipt_incomplete`` names exactly what is absent. When both the receipt
    and the science facet record a capsule science root, they must be equal.
    Never re-executes and never asserts the run *is* reproducible
    (``reproducible_in_fact: null``).

    \b
    Examples:
      nova science receipt verify --capsule runs/run_1
      nova science receipt verify --capsule run_1 --strict --json
    """
    from pydantic import ValidationError

    from novafabric.science.provenance import ScienceProvenanceError

    capsule_dir = _capsule_dir(capsule)
    manifest = _read_manifest(capsule_dir)
    try:
        result = receipt_verification_of(manifest)
    except (ValidationError, ScienceProvenanceError) as exc:
        err_console.print(f"[red]Malformed reproducibility_receipt:[/red] {escape(exc)}")
        _boundary()
        raise typer.Exit(1) from exc
    if result is None:
        if json_out:
            print(json.dumps(receipt_verify_record(result), indent=2))
        else:
            console.print("No reproducibility_receipt in this capsule.")
            _boundary()
        raise typer.Exit(1)

    failed = not result.ok or (strict and not result.complete)
    if json_out:
        print(json.dumps(receipt_verify_record(result), indent=2, sort_keys=True))
        raise typer.Exit(1 if failed else 0)

    mark = "[green]ok[/green]" if result.sealed_into_root else "[red]MISMATCH[/red]"
    console.print(f"sealed_into_root: {mark}")
    console.print(f"  declared: {escape(result.declared_root)}")
    console.print(f"  expected: {escape(result.expected_root)}")
    root_mark = {None: "not compared", True: "ok", False: "[red]MISMATCH[/red]"}
    console.print(f"capsule_root_matches: {root_mark[result.capsule_root_matches]}")
    console.print(f"incomplete_declared_correctly: {escape(result.incomplete_declared_correctly)}")
    console.print(f"receipt_incomplete: {escape(result.receipt_incomplete or '[]')}")
    console.print(_determinism_line(result.determinism_class))
    console.print("re_executed: false   reproducible_in_fact: null")
    _boundary()
    raise typer.Exit(1 if failed else 0)


# ── lab / instrument (NF-322, NF-329) ─────────────────────────────────────


def _lab_boundary() -> None:
    from novafabric.science.lab import LAB_BOUNDARY

    console.print(f"[dim]{escape(LAB_BOUNDARY)}[/dim]", soft_wrap=True)


def _load_lab(manifest: dict[str, Any]) -> Any:
    """Parse lab provenance, exiting 1 (with the boundary line) when malformed."""
    from pydantic import ValidationError

    from novafabric.science.lab import lab_from_capsule
    from novafabric.science.provenance import ScienceProvenanceError

    try:
        return lab_from_capsule(manifest)
    except (ValidationError, ScienceProvenanceError) as exc:
        # The message names the field and rule, never a rejected value.
        err_console.print(f"[red]Malformed lab / instrument provenance:[/red] {escape(exc)}")
        _lab_boundary()
        raise typer.Exit(1) from exc


def _instrument_rows(lab: Any) -> list[dict[str, Any]]:
    return [r.model_dump(mode="json", exclude_none=True) for r in lab.instruments]


def lab_show_record(lab: Any) -> dict[str, Any]:
    """The record ``lab show --json`` prints for *lab* (``None``: nothing recorded)."""
    body: dict[str, Any] = {
        "lab_experiment": None,
        "instrument_provenance": [],
        "controls_lab": False,
        "reads_telemetry": False,
    }
    if lab is not None:
        if lab.experiment is not None:
            body["lab_experiment"] = lab.experiment.model_dump(mode="json", exclude_none=True)
        body["instrument_provenance"] = _instrument_rows(lab)
    return body


def instrument_show_record(lab: Any) -> dict[str, Any]:
    """The record ``instrument show --json`` prints for *lab* (``None``: nothing recorded)."""
    rows = _instrument_rows(lab) if lab is not None else []
    return {"instrument_provenance": rows, "reads_telemetry": False}


@lab_app.command("show")
def lab_show(
    capsule: Annotated[str, typer.Option("--capsule", help="Capsule directory or run id.")],
    json_out: Annotated[bool, typer.Option("--json", help="Emit the blocks as JSON.")] = False,
) -> None:
    """Print a capsule's declared lab experiment and its instruments (NF-322).

    Declarations only: NovaFabric never dispatched, scheduled or controlled the
    experiment, and never read instrument telemetry.

    \b
    Examples:
      nova science lab show --capsule runs/run_1
      nova science lab show --capsule run_1 --json
    """
    lab = _load_lab(_read_manifest(_capsule_dir(capsule)))
    if json_out:
        print(json.dumps(lab_show_record(lab), indent=2, sort_keys=True))
        raise typer.Exit(0)
    if lab is None or lab.experiment is None:
        console.print("No lab_experiment in this capsule.")
    else:
        exp = lab.experiment
        console.print(f"lab_kind: {escape(exp.lab_kind)}   sim_to_real: {escape(exp.sim_to_real)}")
        console.print(f"run_id: {exp.run_id}", markup=False)
        console.print(f"protocol_ref: {escape(exp.protocol_ref)}")
        console.print(f"outcome_digest: {escape(exp.outcome_digest)}")
        console.print(f"started_at: {escape(exp.started_at or '(not declared)')}")
        console.print(f"node_ref: {escape(exp.node_ref or '(none)')}")
        console.print(f"instrument_refs: {len(exp.instrument_refs)}")
        console.print(f"experiment_digest: {escape(exp.experiment_digest)}")
    if lab is not None and lab.instruments:
        console.print(f"instruments recorded: {len(lab.instruments)}")
    _lab_boundary()


def lab_verification_of(manifest: dict[str, Any], lab: Any) -> Any:
    """What ``lab verify`` checks for *lab*; ``None`` when no experiment is declared."""
    from novafabric.science.lab import verify_lab

    if lab is None or lab.experiment is None:
        return None
    return verify_lab(lab, capsule=manifest)


def lab_verify_record(result: Any) -> dict[str, Any]:
    """The record ``lab verify --json`` prints for *result*."""
    if result is None:
        return {"lab_experiment": None, "verdict": None}
    record: dict[str, Any] = result.model_dump(mode="json")
    record["ok"] = result.ok
    return record


@lab_app.command("verify")
def lab_verify(
    capsule: Annotated[str, typer.Option("--capsule", help="Capsule directory or run id.")],
    json_out: Annotated[
        bool, typer.Option("--json", help="Emit the verification as JSON.")
    ] = False,
) -> None:
    """Offline-verify a capsule's declared lab experiment (NF-322 / NF-329).

    Fails (exit 1) when an instrument_ref resolves to no instrument record, an
    instrument was calibrated after the experiment (or the experiment time is
    unknown), a digest does not re-derive, a ``simulation`` is declared
    ``real``, the ``node_ref`` names no experiment node, or the block is absent
    or malformed (unknown ``lab_kind``, bad digest, telemetry-shaped field).
    Checks coherence of declarations only: ``verdict: null``.

    \b
    Examples:
      nova science lab verify --capsule runs/run_1
      nova science lab verify --capsule run_1 --json
    """
    manifest = _read_manifest(_capsule_dir(capsule))
    result = lab_verification_of(manifest, _load_lab(manifest))
    if result is None:
        if json_out:
            print(json.dumps(lab_verify_record(result), indent=2))
        else:
            console.print("No lab_experiment in this capsule.")
            _lab_boundary()
        raise typer.Exit(1)

    if json_out:
        print(json.dumps(lab_verify_record(result), indent=2, sort_keys=True))
        raise typer.Exit(0 if result.ok else 1)

    def _mark(flag: bool | None) -> str:
        if flag is None:
            return "[dim]not applicable[/dim]"
        return "[green]ok[/green]" if flag else "[red]FAIL[/red]"

    console.print(f"experiment_digest_ok: {_mark(result.experiment_digest_ok)}")
    root_mark = {None: "not compared", True: "ok", False: "[red]MISMATCH[/red]"}
    console.print(f"capsule_root_matches: {root_mark[result.capsule_root_matches]}")
    console.print(f"instrument_digests_ok: {_mark(result.instrument_digests_ok)}")
    for name in result.tampered_instruments:
        console.print(f"  tampered: {name}", markup=False)
    console.print(f"instrument_refs_resolve: {_mark(result.instrument_refs_resolve)}")
    for ref in result.unresolved_instrument_refs:
        console.print(f"  unresolved: {escape(ref)}")
    console.print(
        f"calibration_not_after_experiment: {_mark(result.calibration_not_after_experiment)}"
    )
    console.print(
        f"  experiment_time: {escape(result.experiment_time or 'unknown')} "
        f"({escape(result.experiment_time_source or 'no started_at / created_at')})"
    )
    for name in result.calibrated_after_experiment:
        console.print(f"  calibrated after experiment: {name}", markup=False)
    console.print(f"sim_to_real_consistent: {_mark(result.sim_to_real_consistent)}")
    console.print(f"lineage_node_resolves: {_mark(result.lineage_node_resolves)}")
    if result.unreferenced_instruments:
        console.print(
            "unreferenced instruments (informational): "
            + ", ".join(result.unreferenced_instruments),
            markup=False,
        )
    console.print("controls_lab: false   reads_telemetry: false   verdict: null")
    _lab_boundary()
    raise typer.Exit(0 if result.ok else 1)


@instrument_app.command("show")
def instrument_show(
    capsule: Annotated[str, typer.Option("--capsule", help="Capsule directory or run id.")],
    json_out: Annotated[
        bool, typer.Option("--json", help="Emit the instrument records as JSON.")
    ] = False,
) -> None:
    """Print a capsule's declared instrument / calibration provenance (NF-329).

    Firmware and calibration are *declared* digests and timestamps; NovaFabric
    never contacts the instrument or reads its telemetry.

    \b
    Examples:
      nova science instrument show --capsule runs/run_1
      nova science instrument show --capsule run_1 --json
    """
    lab = _load_lab(_read_manifest(_capsule_dir(capsule)))
    rows = _instrument_rows(lab) if lab is not None else []
    if json_out:
        print(json.dumps(instrument_show_record(lab), indent=2, sort_keys=True))
        raise typer.Exit(0)
    if not rows:
        console.print("No instrument_provenance in this capsule.")
    for row in rows:
        console.print(f"{row['instrument_id']} ({row['instrument_class']})", markup=False)
        console.print(f"  firmware_digest: {escape(row['firmware_digest'])}")
        console.print(f"  calibration_ref: {escape(row['calibration_ref'])}")
        console.print(f"  calibration_timestamp: {escape(row['calibration_timestamp'])}")
        console.print(f"  manufacturer_ref: {row['manufacturer_ref']}", markup=False)
        console.print(f"  record_digest: {escape(row['record_digest'])}")
    _lab_boundary()
