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

"""``nova embodied`` — read and verify ``facets.embodied`` offline (ADR-0162).

Experimental. P2 ships ``odd show`` (NF-303) and ``trajectory verify``
(NF-310); P3 adds ``sim2real show`` / ``sim2real verify`` (NF-304),
``teleop list`` (NF-305) and ``timing show`` (NF-308). All read the capsule
manifest only (plus, for ``sim2real verify``, local artifact files the user
names) — no robot, network, or control-plane contact — and every output
carries the in-mission-boundary line: NovaFabric records; it never actuates
or adjudicates.

**Exit codes are a contract.**

- ``0`` — the command did its job: a record was shown (including "none
  recorded"), or a chain/binding was walked and nothing contradicts it
  (warnings such as an ``unbound`` sim policy never fail).
- ``1`` — the recorded evidence is defective: a trajectory with a broken,
  cyclic or out-of-order link; an ODD block that carries a ruling
  (non-null ``verdict``, ``in_odd: true``); a sim2real binding contradicted
  by a local artifact or naming a different deployment run; or any block with
  a raw payload, a non-digest ref, a PII-shaped operator, out-of-order
  timestamps, or a duplicate clock domain.
- ``2`` — nothing could be checked: the capsule was not found or not readable
  (or over the manifest size cap), a named local artifact could not be read,
  a recorded block could not be walked for raw payloads (it contains itself,
  e.g. a YAML ``&a [*a]`` alias, or nests more than 64 levels deep), or
  (``trajectory verify`` / ``sim2real verify`` only) nothing is recorded. A verifier that
  exits ``0`` on an absent chain would pass exactly the capsules with nothing
  to check.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError
from rich.console import Console

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    MAX_CAPSULE_MANIFEST_BYTES,
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    read_capsule_file,
)
from novafabric.cli._markup import safe as escape

embodied_app = typer.Typer(
    name="embodied",
    help=(
        "Embodied/cyber-physical evidence: ODD record, trajectory chain, sim2real "
        "lineage, teleop handoffs and clock timing, offline (experimental, "
        "ADR-0162). Record-only — never actuates or adjudicates."
    ),
    no_args_is_help=True,
)
odd_app = typer.Typer(
    name="odd",
    help="NF-303 declared ODD + observed excursions (verdict always null).",
    no_args_is_help=True,
)
trajectory_app = typer.Typer(
    name="trajectory",
    help="NF-310 perception→world_model→decision→actuation chain of digests.",
    no_args_is_help=True,
)
sim2real_app = typer.Typer(
    name="sim2real",
    help="NF-304 sim-trained policy → real deployment lineage (unbound is recorded).",
    no_args_is_help=True,
)
teleop_app = typer.Typer(
    name="teleop",
    help="NF-305 autonomy↔human handoffs (pseudonymous operator refs).",
    no_args_is_help=True,
)
timing_app = typer.Typer(
    name="timing",
    help="NF-308 per-clock-domain offset + latency evidence (no clock disciplined).",
    no_args_is_help=True,
)
embodied_app.add_typer(odd_app, name="odd")
embodied_app.add_typer(trajectory_app, name="trajectory")
embodied_app.add_typer(sim2real_app, name="sim2real")
embodied_app.add_typer(teleop_app, name="teleop")
embodied_app.add_typer(timing_app, name="timing")

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

_MANIFEST_NAME = "capsule.yaml"
#: A capsule manifest is metadata; anything larger is refused before parsing
#: so a hostile capsule cannot turn a read-only ``show`` into a memory bomb.
_MAX_MANIFEST_BYTES = MAX_CAPSULE_MANIFEST_BYTES

CapsuleOpt = Annotated[
    str,
    typer.Option(
        "--capsule",
        help="Capsule directory, or a bare run id under the capsule store.",
    ),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")]


def _load_manifest(capsule: str, json_out: bool = False) -> dict[str, Any]:
    """Return the parsed capsule manifest; exit ``2`` when it cannot be read."""
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref

    try:
        capsule_dir = resolve_capsule_ref(capsule)
    except CapsuleRefError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(2) from exc
    try:
        raw = read_capsule_file(capsule_dir, _MANIFEST_NAME, operation="nova embodied")
        if len(raw) > _MAX_MANIFEST_BYTES:
            raise CapsuleFileTooLargeError(_MANIFEST_NAME)
        manifest = _bounded_yaml.safe_load(raw.decode("utf-8"))
    except CapsuleFileTooLargeError as exc:
        err_console.print(
            f"[red]{escape(_MANIFEST_NAME)} exceeds the {escape(_MAX_MANIFEST_BYTES)}-byte "
            f"cap.[/red]"
        )
        raise typer.Exit(2) from exc
    except (OSError, UnicodeDecodeError, yaml.YAMLError, CapsuleEntryError) as exc:
        if json_out and isinstance(exc, _bounded_yaml.YamlLimitError):
            _emit_json(
                {
                    "ok": False,
                    "error": _bounded_yaml.YamlLimitError.__name__,
                    "detail": str(exc),
                    "boundary": _boundary(),
                }
            )
            raise typer.Exit(2) from exc
        err_console.print(f"[red]Could not read {escape(_MANIFEST_NAME)}:[/red] {escape(str(exc))}")
        raise typer.Exit(2) from exc
    if not isinstance(manifest, dict):
        err_console.print(f"[red]{escape(_MANIFEST_NAME)} is not a mapping.[/red]")
        raise typer.Exit(2)
    return manifest


def _embodied_of(manifest: dict[str, Any], json_out: bool = False) -> dict[str, Any] | None:
    """Return ``facets.embodied``, ``None`` when absent; exit ``1`` when damaged."""
    facets = manifest.get("facets")
    embodied = facets.get("embodied") if isinstance(facets, dict) else None
    if embodied is not None and not isinstance(embodied, dict):
        # A damaged block must not read as "nothing was recorded".
        _defect(json_out, "embodied", TypeError("facets.embodied is not a mapping"))
    return embodied


def _load_embodied(capsule: str, json_out: bool = False) -> dict[str, Any] | None:
    """Return the raw ``facets.embodied`` mapping, or ``None`` when absent.

    Exits ``2`` when the capsule cannot be found or read. Raw rather than
    validated so each subcommand validates only the object it reports on: a
    defect in one embodied object must not hide the evidence in another.
    """
    return _embodied_of(_load_manifest(capsule, json_out), json_out)


def _boundary() -> str:
    from novafabric.embodied import IN_MISSION_BOUNDARY

    return IN_MISSION_BOUNDARY


def _emit_json(payload: dict[str, Any]) -> None:
    """Print ``payload`` as JSON, whatever the recorded block's extra fields hold.

    Every embodied model is ``extra="allow"``, and ``capsule.yaml`` is YAML: an
    unquoted ``recorded_on: 2024-05-01`` extra arrives as a ``date``, and a
    nested mapping can mix integer and string keys. Neither is a defect in the
    evidence, so neither may turn ``--json`` into a traceback: a value JSON has
    no type for is written as its string form (dates as ISO-8601), and keys are
    left in recorded order when they cannot be sorted.
    """
    try:
        text = json.dumps(payload, indent=2, sort_keys=True, default=str)
    except TypeError:  # mixed key types cannot be ordered
        text = json.dumps(payload, indent=2, default=str)
    typer.echo(text)


def _unwalkable(json_out: bool, kind: str, exc: Exception) -> None:
    """Report a recorded object that could not be walked at all, and exit ``2``.

    A cyclic or over-deep block (``BoundaryPayloadError``) was never fully
    checked for raw payloads, so it is "nothing could be checked", not a
    defect finding (owner rule A70).
    """
    if json_out:
        _emit_json(
            {
                "ok": False,
                "error": type(exc).__name__,
                "detail": str(exc),
                "boundary": _boundary(),
            }
        )
    else:
        err_console.print(
            f"[red]Could not check the {escape(kind)} record:[/red] {escape(str(exc))}"
        )
        console.print(_boundary())
    raise typer.Exit(2)


def _defect(json_out: bool, kind: str, exc: Exception) -> None:
    """Report a defective recorded object and exit ``1``."""
    name = type(exc).__name__
    if json_out:
        _emit_json({"ok": False, "error": name, "detail": str(exc), "boundary": _boundary()})
    else:
        err_console.print(
            f"[red]Defective {escape(kind)} record ({escape(name)}):[/red] "
            f"{escape(str(exc))}"
        )
        console.print(_boundary())
    raise typer.Exit(1)


# ── nova embodied odd show ────────────────────────────────────────────────


@odd_app.command("show")
def odd_show_cmd(capsule: CapsuleOpt, json_out: JsonOpt = False) -> None:
    """Show the declared ODD and observed excursions (NF-303). Verdict is always null.

    Exits 1 if the recorded block carries a ruling (non-null ``verdict`` or an
    excursion marked ``in_odd: true``) or is otherwise malformed; 2 if the
    capsule cannot be read. No ODD recorded is reported, not failed.

    \b
    Examples:
      nova embodied odd show --capsule ./capsules/run-01HX
      nova embodied odd show --capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX --json
    """
    from novafabric.embodied import (
        AdjudicationRefusedError,
        BoundaryPayloadError,
        ExcursionOrderError,
        InvalidReferenceError,
        InvalidTimestampError,
        OddConformance,
        RawPayloadRejectedError,
    )

    embodied = _load_embodied(capsule, json_out)
    raw = None if embodied is None else embodied.get("odd")
    if raw is None:
        if json_out:
            _emit_json(not_recorded_record())
        else:
            console.print(
                "No ODD record in this capsule — nothing was recorded, which is "
                "not a finding about the system's operating domain."
            )
            console.print(_boundary())
        return
    try:
        odd = OddConformance.model_validate(raw)
    except BoundaryPayloadError as exc:
        _unwalkable(json_out, "ODD", exc)
        return  # pragma: no cover - _unwalkable always exits
    except (
        AdjudicationRefusedError,
        ExcursionOrderError,
        InvalidReferenceError,
        InvalidTimestampError,
        RawPayloadRejectedError,
        ValidationError,
    ) as exc:
        _defect(json_out, "ODD", exc)
        return  # pragma: no cover - _defect always exits

    if json_out:
        _emit_json(odd_show_record(odd))
        return
    console.print(f"odd_ref: {escape(odd.odd_ref)}")
    console.print(f"excursions: {len(odd.excursions)}")
    for index, excursion in enumerate(odd.excursions):
        console.print(
            f"  [{escape(index)}] {escape(excursion.ts)}  {escape(excursion.condition)}: "
            f"{escape(excursion.observed)}  (in_odd: false)"
        )
    if not odd.excursions:
        console.print(
            "  none recorded — not a finding that the system stayed inside its declared ODD"
        )
    console.print(
        "verdict: null — NovaFabric records declared bounds and observed "
        "excursions; the safety judgement is the operator's assurance case."
    )
    console.print(_boundary())


# ── nova embodied trajectory verify ───────────────────────────────────────


def trajectory_hops_of(raw: Any) -> list[Any]:
    """The hops of a recorded trajectory, as ``trajectory verify`` reads them.

    Raises ``TypeError`` when *raw* is not a list, and the hop model's own
    errors for a hop it refuses.
    """
    from novafabric.embodied import TrajectoryHop

    if not isinstance(raw, list):
        raise TypeError("facets.embodied.trajectory must be a list of hops")
    return [TrajectoryHop.model_validate(hop) for hop in raw]


def trajectory_verify_record(report: Any) -> dict[str, Any]:
    """The record ``trajectory verify --json`` prints for *report* (``None``: nothing recorded)."""
    if report is None:
        return {"recorded": False, "ok": False, "boundary": _boundary()}
    return {"recorded": True, "ok": report.ok, **report.model_dump(), "boundary": _boundary()}


@trajectory_app.command("verify")
def trajectory_verify_cmd(capsule: CapsuleOpt, json_out: JsonOpt = False) -> None:
    """Walk the perception→actuation chain offline (NF-310): acyclic, no broken parent.

    Exits 0 when the chain is intact, 1 naming each broken/cyclic/out-of-order
    hop (or a malformed hop), 2 when no trajectory is recorded or the capsule
    cannot be read. Stage regressions are reported as warnings, never fatal.

    \b
    Examples:
      nova embodied trajectory verify --capsule ./capsules/run-01HX
      nova embodied trajectory verify --capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX --json
    """
    from novafabric.embodied import (
        BoundaryPayloadError,
        InvalidReferenceError,
        InvalidTimestampError,
        RawPayloadRejectedError,
        walk_trajectory,
    )

    embodied = _load_embodied(capsule, json_out)
    raw = None if embodied is None else embodied.get("trajectory")
    if raw is None:
        if json_out:
            _emit_json(trajectory_verify_record(None))
        else:
            err_console.print(
                "No trajectory recorded in this capsule — nothing to verify (absent is not a pass)."
            )
            console.print(_boundary())
        raise typer.Exit(2)
    try:
        hops = trajectory_hops_of(raw)
    except BoundaryPayloadError as exc:
        _unwalkable(json_out, "trajectory", exc)
        return  # pragma: no cover - _unwalkable always exits
    except (
        InvalidReferenceError,
        InvalidTimestampError,
        RawPayloadRejectedError,
        TypeError,
        ValidationError,
    ) as exc:
        _defect(json_out, "trajectory", exc)
        return  # pragma: no cover - _defect always exits

    report = walk_trajectory(hops)
    if json_out:
        _emit_json(trajectory_verify_record(report))
    else:
        status = "OK" if report.ok else "BROKEN"
        console.print(f"trajectory: {escape(report.hop_count)} hop(s) — {escape(status)}")
        console.print(
            f"  acyclic: {escape(report.acyclic)}  no_broken_parent: "
            f"{escape(report.no_broken_parent)}  "
            f"monotonic: {escape(report.monotonic)}  complete: {escape(report.complete)}"
        )
        for finding in report.findings:
            where = "chain" if finding.hop_index is None else f"hop {finding.hop_index}"
            console.print(
                f"  {escape(finding.severity.upper())} {escape(finding.code)} "
                f"({escape(where)}): {escape(finding.message)}"
            )
        console.print(
            "The chain is declared/observed artifact digests; NovaFabric walked it "
            "and re-derived nothing."
        )
        console.print(_boundary())
    if not report.ok:
        raise typer.Exit(1)


# ── shared P3 helpers ─────────────────────────────────────────────────────

#: Bound on NF-202 checkpoint digests read for the sim2real cross-check.
_MAX_CHECKPOINTS = 10_000


def not_recorded_record(*, verify: bool = False) -> dict[str, Any]:
    """What ``--json`` prints for an object the capsule did not record."""
    payload: dict[str, Any] = {"recorded": False, "boundary": _boundary()}
    if verify:
        payload["ok"] = False
    return payload


def odd_show_record(odd: Any) -> dict[str, Any]:
    """The record ``odd show --json`` prints for a validated *odd*."""
    return {
        "recorded": True,
        "odd": odd.model_dump(exclude_none=True),
        "excursion_count": len(odd.excursions),
        "boundary": _boundary(),
    }


def sim2real_show_record(lineage: Any) -> dict[str, Any]:
    """The record ``sim2real show --json`` prints for a validated *lineage*."""
    return {
        "recorded": True,
        "sim2real": lineage.model_dump(exclude_none=True),
        "boundary": _boundary(),
    }


def sim2real_verify_record(report: Any) -> dict[str, Any]:
    """The record ``sim2real verify --json`` prints for *report*."""
    return {"recorded": True, "ok": report.ok, **report.model_dump(), "boundary": _boundary()}


def sim2real_report_of(
    lineage: Any, manifest: dict[str, Any], artifact_digests: dict[Any, str]
) -> Any:
    """Walk *lineage* against what the capsule *manifest* itself recorded."""
    from novafabric.embodied import verify_sim2real

    run_id = manifest.get("run_id")
    return verify_sim2real(
        lineage,
        capsule_run_id=run_id if isinstance(run_id, str) else None,
        checkpoint_digests=_checkpoint_digests(manifest),
        artifact_digests=artifact_digests,
    )


def teleop_handoffs_of(raw: Any) -> list[Any]:
    """The validated handoffs of a recorded ``teleop`` value."""
    from novafabric.embodied import TeleopHandoff
    from novafabric.embodied.teleop import (
        MAX_HANDOFFS,
        HandoffOrderError,
        check_handoff_sequence,
    )

    if not isinstance(raw, list):
        raise TypeError("facets.embodied.teleop must be a list of handoffs")
    if len(raw) > MAX_HANDOFFS:  # before validating each of them
        raise HandoffOrderError(
            f"{len(raw)} teleop handoffs exceed the {MAX_HANDOFFS}-record cap"
        )
    handoffs = [TeleopHandoff.model_validate(item) for item in raw]
    check_handoff_sequence(handoffs)
    return handoffs


def teleop_list_record(handoffs: list[Any], direction: str | None) -> dict[str, Any]:
    """The record ``teleop list --json`` prints, narrowed to *direction* when given."""
    from novafabric.embodied import handoff_findings

    shown = [
        (i, h) for i, h in enumerate(handoffs) if direction is None or h.direction == direction
    ]
    return {
        "recorded": True,
        "handoff_count": len(handoffs),
        "shown": len(shown),
        "handoffs": [{"index": i, **h.model_dump(exclude_none=True)} for i, h in shown],
        "findings": [f.model_dump() for f in handoff_findings(handoffs)],
        "boundary": _boundary(),
    }


def timing_entries_of(raw: Any) -> list[Any]:
    """The validated clock-domain entries of a recorded ``timing`` value."""
    from novafabric.embodied import ClockTiming
    from novafabric.embodied.timing import (
        MAX_CLOCK_DOMAINS,
        ClockDomainConflictError,
        check_timing_sequence,
    )

    if not isinstance(raw, list):
        raise TypeError("facets.embodied.timing must be a list of clock-domain entries")
    if len(raw) > MAX_CLOCK_DOMAINS:  # before validating each of them
        raise ClockDomainConflictError(
            f"{len(raw)} clock domains exceed the {MAX_CLOCK_DOMAINS}-entry cap"
        )
    entries = [ClockTiming.model_validate(item) for item in raw]
    check_timing_sequence(entries)
    return entries


def timing_findings_of(entries: list[Any], embodied: dict[str, Any] | None) -> list[Any]:
    """Warnings for *entries* against the clock domains the sensor streams name."""
    from novafabric.embodied import timing_findings

    sensors = embodied.get("sensors") if embodied is not None else None
    domains = (
        [s.get("clock_domain") for s in sensors or [] if isinstance(s, dict)]
        if isinstance(sensors, list)
        else []
    )
    return list(timing_findings(entries, [d for d in domains if isinstance(d, str)]))


def timing_show_record(entries: list[Any], findings: list[Any]) -> dict[str, Any]:
    """The record ``timing show --json`` prints."""
    return {
        "recorded": True,
        "timing": [e.model_dump(exclude_none=True) for e in entries],
        "findings": [f.model_dump() for f in findings],
        "boundary": _boundary(),
    }


def _not_recorded(json_out: bool, what: str, why: str, *, verify: bool = False) -> None:
    """Report an absent object: exit 0 for ``show``/``list``, 2 for ``verify``."""
    if json_out:
        _emit_json(not_recorded_record(verify=verify))
    else:
        printer = err_console if verify else console
        printer.print(f"No {escape(what)} recorded in this capsule — {escape(why)}")
        console.print(_boundary())
    if verify:
        raise typer.Exit(2)


def _p3_errors() -> tuple[type[Exception], ...]:
    """Every named error a P3 object's validation can raise."""
    from novafabric.embodied import (
        ClockDomainConflictError,
        HandoffOrderError,
        InvalidClockDomainError,
        InvalidDeploymentRunError,
        InvalidLatencyError,
        InvalidReferenceError,
        InvalidTimestampError,
        InvalidTimingValueError,
        InvalidTriggerError,
        OperatorIdentityError,
        RawPayloadRejectedError,
    )

    return (
        ClockDomainConflictError,
        HandoffOrderError,
        InvalidClockDomainError,
        InvalidDeploymentRunError,
        InvalidLatencyError,
        InvalidReferenceError,
        InvalidTimestampError,
        InvalidTimingValueError,
        InvalidTriggerError,
        OperatorIdentityError,
        RawPayloadRejectedError,
        TypeError,
        ValidationError,
    )


def embodied_record_errors() -> tuple[type[Exception], ...]:
    """Every named error a recorded embodied object can be refused with."""
    from novafabric.embodied import (
        AdjudicationRefusedError,
        BoundaryPayloadError,
        ExcursionOrderError,
    )

    return (*_p3_errors(), AdjudicationRefusedError, BoundaryPayloadError, ExcursionOrderError)


def _load_sim2real(json_out: bool, raw: Any) -> Any:
    from novafabric.embodied import BoundaryPayloadError, Sim2RealLineage

    try:
        return Sim2RealLineage.model_validate(raw)
    except BoundaryPayloadError as exc:
        _unwalkable(json_out, "sim2real", exc)
    except _p3_errors() as exc:
        _defect(json_out, "sim2real", exc)


def _checkpoint_digests(manifest: dict[str, Any]) -> list[str]:
    """NF-202 ``checkpoint_digest`` values of this capsule, bounded, raw-read."""
    facets = manifest.get("facets")
    provenance = facets.get("model_provenance") if isinstance(facets, dict) else None
    chain = provenance.get("checkpoint_chain") if isinstance(provenance, dict) else None
    if not isinstance(chain, list):
        return []
    return [
        hop["checkpoint_digest"]
        for hop in chain[:_MAX_CHECKPOINTS]
        if isinstance(hop, dict) and isinstance(hop.get("checkpoint_digest"), str)
    ]


# ── nova embodied sim2real show ───────────────────────────────────────────


@sim2real_app.command("show")
def sim2real_show_cmd(capsule: CapsuleOpt, json_out: JsonOpt = False) -> None:
    """Show the sim-trained policy → real deployment binding (NF-304).

    Exits 1 if the recorded block is malformed (non-digest ref, bad run id,
    raw payload); 2 if the capsule cannot be read. None recorded is reported,
    not failed. ``unbound: true`` is shown as recorded — never an error.

    \b
    Examples:
      nova embodied sim2real show --capsule ./capsules/run-01HX
      nova embodied sim2real show --capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX --json
    """
    embodied = _load_embodied(capsule, json_out)
    raw = None if embodied is None else embodied.get("sim2real")
    if raw is None:
        _not_recorded(
            json_out, "sim2real binding", "which says nothing about where the policy came from."
        )
        return
    lineage = _load_sim2real(json_out, raw)
    if json_out:
        _emit_json(sim2real_show_record(lineage))
        return
    console.print(f"sim_policy_ref:    {escape(lineage.sim_policy_ref or '(none recorded)')}")
    console.print(f"sim_env_ref:       {escape(lineage.sim_env_ref)}")
    console.print(f"randomization_ref: {escape(lineage.randomization_ref or '(none declared)')}")
    console.print(f"deployment_run_id: {escape(lineage.deployment_run_id)}")
    console.print(f"unbound:           {escape(str(lineage.unbound).lower())}")
    if lineage.unbound:
        console.print(
            "  the policy's simulation origin is recorded but not pinned — recorded, not fatal"
        )
    console.print(_boundary())


# ── nova embodied sim2real verify ─────────────────────────────────────────


@sim2real_app.command("verify")
def sim2real_verify_cmd(
    capsule: CapsuleOpt,
    policy: Annotated[
        Path | None,
        typer.Option(
            "--policy", dir_okay=False, help="Local policy checkpoint to re-hash vs sim_policy_ref."
        ),
    ] = None,
    env: Annotated[
        Path | None,
        typer.Option(
            "--env", dir_okay=False, help="Local sim/world config to re-hash vs sim_env_ref."
        ),
    ] = None,
    randomization: Annotated[
        Path | None,
        typer.Option(
            "--randomization",
            dir_okay=False,
            help="Local domain-randomization spec to re-hash vs randomization_ref.",
        ),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Walk the sim→real binding offline (NF-304).

    Checks that ``deployment_run_id`` names this capsule, whether
    ``sim_policy_ref`` appears in this capsule's NF-202 checkpoint chain, and —
    for each local file given — that it hashes to the recorded digest. Exits 0
    when something was compared and nothing contradicts the record (an
    ``unbound`` policy is a warning: recorded, not fatal), 1 on a digest or
    deployment mismatch or a malformed block, 2 when nothing is recorded,
    nothing could be compared, or a capsule/file cannot be read.

    \b
    Examples:
      nova embodied sim2real verify --capsule ./capsules/run-01HX
      nova embodied sim2real verify --capsule 01HXAY --policy ./policy.ckpt --json
    """
    from novafabric.embodied import ArtifactReadError, digest_artifact_file

    manifest = _load_manifest(capsule, json_out)
    embodied = _embodied_of(manifest, json_out)
    raw = None if embodied is None else embodied.get("sim2real")
    if raw is None:
        _not_recorded(
            json_out, "sim2real binding", "nothing to verify (absent is not a pass).", verify=True
        )
        return  # pragma: no cover - _not_recorded exits for verify
    lineage = _load_sim2real(json_out, raw)

    supplied = {"sim_policy_ref": policy, "sim_env_ref": env, "randomization_ref": randomization}
    digests: dict[Any, str] = {}
    for field, path in supplied.items():
        if path is None:
            continue
        try:
            digests[field] = digest_artifact_file(path)
        except ArtifactReadError as exc:
            err_console.print(
                f"[red]Could not hash {escape(field)} artifact:[/red] "
                f"{escape(str(exc))}"
            )
            raise typer.Exit(2) from exc

    report = sim2real_report_of(lineage, manifest, digests)
    if json_out:
        _emit_json(sim2real_verify_record(report))
    else:
        status = "OK" if report.ok else "CONTRADICTED" if report.compared else "NOT CHECKED"
        console.print(f"sim2real: {escape(status)}")
        console.print(
            f"  unbound: {escape(str(report.unbound).lower())}  "
            f"deployment_matches: {escape(report.deployment_matches)}  "
            f"checkpoint_chain_bound: {escape(str(report.checkpoint_chain_bound).lower())}"
        )
        for finding in report.findings:
            console.print(
                f"  {escape(finding.severity.upper())} {escape(finding.code)}: "
                f"{escape(finding.message)}"
            )
        console.print(
            "Walked recorded digests only; no simulation was re-run and no policy was loaded."
        )
        console.print(_boundary())
    if not report.compared:
        raise typer.Exit(2)
    if not report.ok:
        raise typer.Exit(1)


# ── nova embodied teleop list ─────────────────────────────────────────────


@teleop_app.command("list")
def teleop_list_cmd(
    capsule: CapsuleOpt,
    direction: Annotated[
        str | None,
        typer.Option(
            "--direction",
            help="Only show handoffs in this direction (autonomy_to_human | human_to_autonomy).",
        ),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """List recorded autonomy↔human handoffs (NF-305). Operators are pseudonymous.

    Exits 1 if any recorded handoff is malformed (PII-shaped operator ref,
    prose trigger, out-of-range latency, out-of-order ``ts``); 2 if the capsule
    cannot be read or ``--direction`` is not a known direction. None recorded
    is reported, not failed. A repeated direction is a warning, never fatal.

    \b
    Examples:
      nova embodied teleop list --capsule ./capsules/run-01HX
      nova embodied teleop list --capsule 01HXAY --direction autonomy_to_human --json
    """
    from novafabric.embodied import BoundaryPayloadError, handoff_findings

    if direction is not None and direction not in ("autonomy_to_human", "human_to_autonomy"):
        err_console.print("[red]--direction must be autonomy_to_human or human_to_autonomy.[/red]")
        raise typer.Exit(2)
    embodied = _load_embodied(capsule, json_out)
    raw = None if embodied is None else embodied.get("teleop")
    if raw is None:
        _not_recorded(json_out, "teleop handoff", "which is not a finding that no human took over.")
        return
    try:
        handoffs = teleop_handoffs_of(raw)
    except BoundaryPayloadError as exc:
        _unwalkable(json_out, "teleop", exc)
        return  # pragma: no cover - _unwalkable always exits
    except _p3_errors() as exc:
        _defect(json_out, "teleop", exc)
        return  # pragma: no cover - _defect always exits

    findings = handoff_findings(handoffs)
    shown = [
        (i, h) for i, h in enumerate(handoffs) if direction is None or h.direction == direction
    ]
    if json_out:
        _emit_json(teleop_list_record(handoffs, direction))
        return
    console.print(f"teleop handoffs: {len(handoffs)} recorded, {len(shown)} shown")
    for index, handoff in shown:
        console.print(
            f"  [{escape(index)}] {escape(handoff.ts)}  {escape(handoff.direction)}  "
            f"operator={escape(handoff.operator_ref)}  trigger={escape(handoff.trigger)}  "
            f"latency_ms={handoff.latency_ms:g}"
        )
    for finding in findings:
        console.print(
            f"  WARNING {escape(finding.code)} (handoff {escape(finding.index)}): "
            f"{escape(finding.message)}"
        )
    console.print(
        "Handoffs are recorded, not performed or evaluated; operator refs are pseudonymous."
    )
    console.print(_boundary())


# ── nova embodied timing show ─────────────────────────────────────────────


@timing_app.command("show")
def timing_show_cmd(capsule: CapsuleOpt, json_out: JsonOpt = False) -> None:
    """Show per-clock-domain offset and latency evidence (NF-308).

    Warns for each sensor stream stamped against a clock domain the timing
    block does not describe. Exits 1 if the block is malformed (duplicate
    domain, non-finite or out-of-range value); 2 if the capsule cannot be
    read. None recorded is reported, not failed.

    \b
    Examples:
      nova embodied timing show --capsule ./capsules/run-01HX
      nova embodied timing show --capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX --json
    """
    from novafabric.embodied import BoundaryPayloadError

    embodied = _load_embodied(capsule, json_out)
    raw = None if embodied is None else embodied.get("timing")
    if raw is None:
        _not_recorded(json_out, "timing evidence", "clock offsets and latencies are unrecorded.")
        return
    try:
        entries = timing_entries_of(raw)
    except BoundaryPayloadError as exc:
        _unwalkable(json_out, "timing", exc)
        return  # pragma: no cover - _unwalkable always exits
    except _p3_errors() as exc:
        _defect(json_out, "timing", exc)
        return  # pragma: no cover - _defect always exits

    findings = timing_findings_of(entries, embodied)
    if json_out:
        _emit_json(timing_show_record(entries, findings))
        return
    console.print(f"clock domains: {len(entries)}")
    for entry in entries:
        offset = "unrecorded" if entry.offset_ms is None else f"{entry.offset_ms:g}"
        console.print(
            f"  {escape(entry.clock_domain)}  source={escape(entry.source)}  "
            f"offset_ms={escape(offset)}  "
            f"max_observed_latency_ms={entry.max_observed_latency_ms:g}"
        )
    for finding in findings:
        console.print(f"  WARNING {escape(finding.code)}: {escape(finding.message)}")
    console.print(
        "Timing is declared/observed evidence; NovaFabric synchronized, steered or "
        "corrected no clock."
    )
    console.print(_boundary())


__all__ = ["embodied_app"]
