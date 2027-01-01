"""Attribute energy to a capsule's actions (ADR-0093 §A1/§A4).

Runs at capsule finalization (cold path), reading the action streams and the
energy samples (when present) to emit one :class:`EnergyReceipt` per action into
``energy-receipts.jsonl``. The degrade-safe default — no per-action counter —
produces honest ``unavailable`` receipts, the common case on hardware that
cannot attribute per-process energy.
"""

from __future__ import annotations

import json
import socket
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    open_capsule_member_for_write,
    read_required_capsule_member,
)
from novafabric._lines import parse_jsonl_text, split_lines
from novafabric._safe_path import named_directory
from novafabric.capsule.ulid_util import new_ulid
from novafabric.capture.record_roles import logical_model_calls
from novafabric.energy._readers import _RAPL_BASE, probe_counters
from novafabric.energy._receipt import (
    ActionKind,
    ActionRef,
    AttributionMethod,
    CarbonAccountingMode,
    Confidence,
    CounterName,
    EnergyReceipt,
    Hardware,
    MeasurementScope,
    MeasurementSource,
    _now_iso,
    unavailable_receipt,
    without_enclosing_totals,
)
from novafabric.energy._sampler import SAMPLES_FILE

#: capsule action streams and the action kind each records
_ACTION_STREAMS: dict[str, ActionKind] = {
    "model-calls.jsonl": ActionKind.MODEL_CALL,
    "tool-calls.jsonl": ActionKind.TOOL_CALL,
}

#: candidate keys probed (in order) for an action id
_ID_KEYS = ("model_call_id", "tool_call_id", "call_id", "event_id", "id", "span_id")

RECEIPTS_FILE = "energy-receipts.jsonl"


class EnergySamplesError(ValueError):
    """A sample in ``energy-samples.jsonl`` holds a counter value that is not a number."""


def _iter_jsonl(path: Path) -> Iterator[dict[str, object]]:
    # Absent: no records. Present but unusable (a link, FIFO, directory):
    # CapsuleRequiredFileError -- energy is never apportioned over a stand-in.
    capsule_text = read_required_capsule_member(path, operation="energy attribution")
    for _, record in parse_jsonl_text(capsule_text or "")[0]:
        yield record


def _first_id(record: dict[str, object]) -> str:
    for key in _ID_KEYS:
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    return new_ulid()


def _read_run_id(capsule_dir: Path) -> str:
    # Present but unusable: CapsuleRequiredFileError, never a fresh random run id
    # on receipts that belong to the recorded run.
    capsule_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="energy attribution"
    )
    try:
        loaded = _bounded_yaml.safe_load(capsule_text or "")
    except _bounded_yaml.YamlLimitError:
        raise
    except yaml.YAMLError:
        return new_ulid()
    if isinstance(loaded, dict):
        run_id = loaded.get("run_id")
        if isinstance(run_id, str) and run_id:
            return run_id
    return new_ulid()


def _iter_actions(
    capsule_dir: Path,
) -> Iterator[tuple[ActionKind, dict[str, object]]]:
    """Yield ``(kind, record)`` for every action across the capsule streams."""
    for stream, kind in _ACTION_STREAMS.items():
        records: Iterable[dict[str, object]] = _iter_jsonl(capsule_dir / stream)
        if kind is ActionKind.MODEL_CALL:
            # ADR-0305: a transport record is a wire attempt, not an action.
            records = logical_model_calls(records)
        for record in records:
            yield kind, record


def _action_wall_clock_s(record: dict[str, object]) -> float | None:
    """Best-effort wall-clock seconds for an action.

    Prefers an explicit ``duration_ms``/``duration_s``; else differences two
    ISO-8601 ``started_at``/``finished_at`` (or ``started``/``finished``)
    timestamps. Returns ``None`` when no usable timing is recorded.
    """
    for key, scale in (("duration_ms", 1000.0), ("duration_s", 1.0)):
        value = record.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if 0 <= value <= sys.float_info.max:
                return float(value) / scale
    for start_key, end_key in (("started_at", "finished_at"), ("started", "finished")):
        started, finished = record.get(start_key), record.get(end_key)
        if isinstance(started, str) and isinstance(finished, str):
            try:
                t0 = datetime.fromisoformat(started)
                t1 = datetime.fromisoformat(finished)
                delta = (t1 - t0).total_seconds()
            except (ValueError, TypeError):  # TypeError: naive mixed with aware
                continue
            if delta >= 0:
                return delta
    return None


def _integrate_node_joules(capsule_dir: Path) -> tuple[float, CounterName] | None:
    """Integrate node joules from ``energy-samples.jsonl`` (wraparound-safe).

    Sums each domain's delta over every *consecutive* pair of non-gap samples, so
    each counter wrap between two samples is added back once with that domain's
    real ``max_range_uj`` (recorded in the samples), however many wraps a long run
    has. A wrap with no recorded range (samples from before the range was
    recorded) cannot be integrated honestly: the result is ``None``, the
    "no node total" signal that triggers the unavailable fallback — never a guess
    (an earlier version added 2**63 µJ, ~9.2 TJ, per wrap; review misc-3-01).
    A domain missing from one sample is bridged from its last reading. One that
    is missing from the first or the last sample has an unknown share of the run,
    so there is no node total either.
    Returns ``(joules, counter)`` or ``None`` when no usable pair exists.

    Raises:
        EnergySamplesError: a counter or range value is not a number. Leaving
            that sample out could hide a wrap, so no total is built.
    """
    readings: list[tuple[dict[str, int], dict[str, int]]] = []
    for record in _iter_jsonl(capsule_dir / SAMPLES_FILE):
        if record.get("gap") is True:
            continue
        domains = record.get("domains_uj")
        if isinstance(domains, dict) and domains:
            raw_ranges = record.get("max_range_uj")
            try:
                ranges = (
                    {str(k): int(v) for k, v in raw_ranges.items()}
                    if isinstance(raw_ranges, dict)
                    else {}
                )
                counters = {str(k): int(v) for k, v in domains.items()}
            except (TypeError, ValueError, OverflowError) as exc:
                # OverflowError: json accepts Infinity.
                raise EnergySamplesError(
                    f"{SAMPLES_FILE}: sample ts={record.get('ts')!r} holds a counter "
                    f"value that is not a number ({exc})"
                ) from exc
            readings.append((counters, ranges))
    if len(readings) < 2:
        return None
    start_domains = readings[0][0]
    seen = set().union(*(counters for counters, _ in readings))
    if seen - set(start_domains) or seen - set(readings[-1][0]):
        return None
    total_uj = 0
    last: dict[str, int] = {}
    for counters, ranges in readings:
        for domain, value in counters.items():
            if domain in last:
                delta = value - last[domain]
                if delta < 0:
                    wrap = ranges.get(domain)
                    if not wrap or wrap <= 0:
                        return None
                    delta += wrap
                total_uj += delta
            last[domain] = value
    counter = (
        CounterName.RAPL_DRAM
        if all("dram" in d.lower() for d in start_domains)
        else CounterName.RAPL_PKG
    )
    return total_uj / 1_000_000, counter


def _apportioned_receipt(
    *,
    action_ref: ActionRef,
    run_id: str,
    capsule_id: str,
    node_id: str,
    joules: float,
    fraction: float,
    source: MeasurementSource,
    counters_available: list[CounterName],
    wall_clock_s: float | None,
    basis: str,
) -> EnergyReceipt:
    """Build an honest *apportioned* (time-share) receipt.

    The figure is a measured node total shared down to this action by its
    wall-clock fraction — graded ``apportioned``, never ``measured``. The
    ``attribution_basis`` records the fraction so the share is auditable, and
    ``counters_available`` names the backing counter so the forgery guard passes.
    """
    receipt = EnergyReceipt(
        action_ref=action_ref,
        run_id=run_id,
        capsule_id=capsule_id,
        measured_joules=joules * fraction,
        measurement_source=source,
        measurement_scope=MeasurementScope.PER_NODE,
        wall_clock_s=wall_clock_s,
        confidence=Confidence.APPORTIONED,
        attribution_method=AttributionMethod.TIME_SHARE,
        attribution_basis=(
            f"time_share: {fraction:.6f} of {joules:.6f} J node total "
            f"({basis})"
        ),
        carbon_g_co2e=None,
        grid_intensity_g_per_kwh=None,
        carbon_accounting_mode=CarbonAccountingMode.UNKNOWN,
        hardware=Hardware(node_id=node_id, counters_available=counters_available),
        generated_at=_now_iso(),
    )
    return receipt.with_payload_hash()


def attest_capsule(
    capsule_dir: Path,
    *,
    rapl_base: Path = _RAPL_BASE,
    node_id: str | None = None,
) -> list[EnergyReceipt]:
    """Produce energy receipts for every action in the capsule.

    Dispatches to :func:`attest_capsule_with_samples`, which apportions a
    measured node total when ``energy-samples.jsonl`` is present and falls back
    to honest ``unavailable`` receipts otherwise.
    """
    return attest_capsule_with_samples(
        capsule_dir, rapl_base=rapl_base, node_id=node_id
    )


def attest_capsule_with_samples(
    capsule_dir: Path,
    *,
    rapl_base: Path = _RAPL_BASE,
    node_id: str | None = None,
) -> list[EnergyReceipt]:
    """Attribute energy to each action, apportioning from samples when present.

    When ``energy-samples.jsonl`` yields a usable node joule total, every action
    gets an ``apportioned``/``time_share`` receipt whose share is its wall-clock
    fraction of the run (even split when no action has timing). An action with no
    timing among timed ones gets an even ``1/n`` share, never zero, and the
    timed actions share the rest by wall clock. When no usable
    total exists (no samples, or all gap markers), each action gets the honest
    ``unavailable`` receipt — unchanged behaviour.
    """
    run_id = _read_run_id(capsule_dir)
    node = node_id or socket.gethostname()
    capsule_id = f"capsule:{named_directory(capsule_dir).name}"

    integrated = _integrate_node_joules(capsule_dir)
    if integrated is None:
        return _unavailable_receipts(
            capsule_dir,
            rapl_base=rapl_base,
            run_id=run_id,
            node=node,
            capsule_id=capsule_id,
        )

    joules, counter = integrated
    source = (
        MeasurementSource.RAPL_DRAM
        if counter is CounterName.RAPL_DRAM
        else MeasurementSource.RAPL_PKG
    )

    actions: list[tuple[ActionRef, float | None]] = []
    for kind, record in _iter_actions(capsule_dir):
        actions.append(
            (
                ActionRef(kind=kind, id=_first_id(record)),
                _action_wall_clock_s(record),
            )
        )
    if not actions:
        return []

    total_wall = sum(w for _, w in actions if w is not None)
    n = len(actions)
    timed = sum(1 for _, w in actions if w is not None)
    receipts: list[EnergyReceipt] = []
    for ref, wall in actions:
        # Unknown timing is not zero time: an untimed action keeps an even share.
        if total_wall <= 0:
            fraction, basis = 1.0 / n, "even share: no wall-clock time recorded"
        elif wall is None:
            fraction, basis = 1.0 / n, "even share: this action has no timing"
        else:
            fraction = (timed / n) * (wall / total_wall)
            basis = "wall-clock fraction"
            if timed < n:
                basis += f" of the {timed} of {n} actions with timing"
        receipts.append(
            _apportioned_receipt(
                action_ref=ref,
                run_id=run_id,
                capsule_id=capsule_id,
                node_id=node,
                joules=joules,
                fraction=fraction,
                source=source,
                counters_available=[counter],
                wall_clock_s=wall,
                basis=basis,
            )
        )
    return receipts


def _unavailable_receipts(
    capsule_dir: Path,
    *,
    rapl_base: Path,
    run_id: str,
    node: str,
    capsule_id: str,
) -> list[EnergyReceipt]:
    """Honest ``unavailable`` receipts, one per action (no node total)."""
    counters = probe_counters(rapl_base=rapl_base)
    receipts: list[EnergyReceipt] = []
    for kind, record in _iter_actions(capsule_dir):
        receipts.append(
            unavailable_receipt(
                action_ref=ActionRef(kind=kind, id=_first_id(record)),
                run_id=run_id,
                capsule_id=capsule_id,
                node_id=node,
                counters_available=counters,
            )
        )
    return receipts


def write_receipts(
    capsule_dir: Path, receipts: list[EnergyReceipt], *, output: Path | None = None
) -> Path:
    """(Re)write the capsule's energy receipts file and return its path.

    *output* writes them to that file instead of into the capsule.

    Raises :class:`~novafabric._capsule_fs.CapsuleLinkError` when the receipts
    file is a symlink: a link planted in a capsule is never written through.
    Raises :class:`~novafabric.capsule._manifest_write.SealedCapsuleError`, writing
    nothing, when the capsule's seal covers the file (the runner's job-level
    receipts are sealed with the capsule).
    """
    from novafabric.capsule._manifest_write import (  # noqa: PLC0415
        SealedCapsuleError,
        sealed_capsule_protecting,
    )

    path = capsule_dir / RECEIPTS_FILE if output is None else output
    protected = sealed_capsule_protecting(path)
    if protected is not None:
        raise SealedCapsuleError(
            f"capsule {protected} is sealed and the seal covers {path.name}; "
            "writing it would break the seal. Nothing was written."
        )
    from novafabric.capsule._manifest_write import say_uncovered  # noqa: PLC0415

    say_uncovered(path)
    body = "".join(
        json.dumps(receipt.to_record(), separators=(",", ":")) + "\n" for receipt in receipts
    )
    from novafabric.capsule._relist import relisted  # noqa: PLC0415

    with (
        relisted(path),
        open_capsule_member_for_write(path, mode="w", operation="writing energy receipts") as fh,
    ):
        fh.write(body.encode("utf-8"))
    return path


def load_receipts(capsule_dir: Path) -> list[EnergyReceipt]:
    path = capsule_dir / RECEIPTS_FILE
    return [EnergyReceipt.model_validate(record) for record in _iter_jsonl(path)]


class ReceiptLineError(ValueError):
    """A line of ``energy-receipts.jsonl`` that is not a receipt."""

    def __init__(self, line: int, why: str) -> None:
        super().__init__(f"line {line}: {why}")
        self.line = line


def load_receipts_strict(
    capsule_dir: Path, *, check: Callable[[], None] = lambda: None
) -> list[EnergyReceipt]:
    """Every receipt in the file, or an error: no line is ever left out.

    :func:`load_receipts` skips a line that is not a JSON object, which a check,
    a listing or a rewrite of the file must not do. Such a line raises
    :class:`ReceiptLineError` naming its number; bytes that are not UTF-8 raise
    :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`. *check* is called before
    each line, so that a caller with a time limit can stop.
    """
    text = read_required_capsule_member(
        capsule_dir / RECEIPTS_FILE, operation="energy attribution", errors="strict"
    )
    receipts: list[EnergyReceipt] = []
    for number, line in enumerate(split_lines(text or ""), start=1):
        check()
        if not line.strip():
            continue
        try:
            receipts.append(EnergyReceipt.model_validate(json.loads(line)))
        except ValueError as exc:
            raise ReceiptLineError(number, str(exc)) from exc
    return receipts


def job_receipts(capsule_dir: Path) -> list[EnergyReceipt]:
    """The job-level receipts already in the capsule, which attest cannot rebuild.

    :func:`attest_capsule` produces per-action receipts only, so a caller that
    rewrites the receipts file carries these over (the SLURM runner's measured
    ``sacct`` total is one).

    Read with :func:`load_receipts_strict`: the file is about to be rewritten.
    """
    return [
        r
        for r in load_receipts_strict(capsule_dir)
        if r.action_ref.kind in (ActionKind.JOB_STEP, ActionKind.RUN)
    ]


# ── Per-agent joule split (ADR-0146 D1/P1, NF-141 energy side) ────────────
#
# Additive extension: everything above attributes energy to an *action*; this
# regroups those same receipts by the *agent* that performed the action. It
# introduces no new capture and re-reads nothing — the receipts are the
# ADR-0093 record (ADR-0146 D1, "attribute, never re-capture").


@dataclass(frozen=True)
class AgentEnergySplit:
    """Per-agent joules, in integer millijoules, plus what did not attribute.

    Millijoules rather than float joules because the cost-attribution facet
    checks Σ agents == run total *exactly*, and floats do not sum exactly.
    Deliberately a plain dataclass of ints rather than a
    ``novafabric.cost`` model: the energy layer must not depend on the cost
    layer to hand it a number, and the caller wires the two together.
    """

    #: agent_id → attributed millijoules. Agents that measured nothing are
    #: absent from the mapping, never present with 0 (absent ≠ zero).
    by_agent: dict[str, int]
    #: Millijoules from receipts that named no agent, in the same total.
    unattributed_millijoules: int
    #: Sum over every measured or apportioned receipt, i.e. the whole to
    #: conserve.
    total_millijoules: int
    #: ``measured`` only when every contributing receipt was itself measured;
    #: one apportioned receipt in the sum makes the whole agent figure an
    #: estimate, and grading it ``measured`` would launder that (I-4).
    basis: str
    #: Millijoules from receipts that rest on no measurement (``declared``
    #: table or TDP estimates). In none of the figures above: ``basis`` has no
    #: value for them, since both of its values start from a measurement.
    estimated_millijoules: int = 0


def joules_to_millijoules(joules: float) -> int:
    """Convert a receipt's float joules to integer millijoules.

    The one deliberate rounding boundary in the energy→cost path. Goes via
    ``Decimal(str(...))`` rather than ``round(joules * 1000)`` because the
    latter multiplies the float's binary error by a thousand first — 0.0295 J
    becomes 29.499999999999996 mJ and rounds *down*, off by one against the
    decimal value a reader sees in the receipt. ROUND_HALF_UP is chosen over
    Python's default banker's rounding for the same reason: an auditor
    re-deriving the figure by hand will round half up.
    """
    milli = Decimal(str(joules)) * 1000
    return int(milli.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def split_receipts_by_agent(
    receipts: Iterable[EnergyReceipt],
    *,
    agent_of: Callable[[EnergyReceipt], str | None],
) -> AgentEnergySplit:
    """Group ADR-0093 receipts into per-agent millijoules (NF-141).

    A job or run total recorded beside measured actions is left out, since it
    already contains them (:func:`without_enclosing_totals`).

    ``agent_of`` maps a receipt to the agent that performed its action; the
    mapping lives with the caller because receipts carry an ``action_ref``,
    not an ``agent_id``, and only the team graph knows which agent ran which
    action. Returning ``None`` from it is the fail-open answer for an action
    nobody can attribute — those joules land in
    ``unattributed_millijoules`` rather than being dropped from the total or
    charged to an arbitrary agent (I-3).

    Receipts with no figure at all (``measured_joules is None``: the honest
    ``unavailable`` case) contribute to nothing, not to zero — an agent whose
    node had no counter must not read as an agent that burned no energy.

    Only ``measured`` and ``apportioned`` figures are attributed. Any other
    figure (a ``declared`` estimate) is added to ``estimated_millijoules``
    instead, so no estimate reads as derived from a measurement.
    """
    by_agent: dict[str, int] = {}
    unattributed = 0
    total = 0
    estimated = 0
    all_measured = True
    for receipt in without_enclosing_totals(receipts):
        if receipt.measured_joules is None:
            continue
        milli = joules_to_millijoules(receipt.measured_joules)
        if receipt.confidence not in (Confidence.MEASURED, Confidence.APPORTIONED):
            estimated += milli
            continue
        total += milli
        if receipt.confidence is not Confidence.MEASURED:
            all_measured = False
        agent_id = agent_of(receipt)
        if agent_id is None:
            unattributed += milli
        else:
            by_agent[agent_id] = by_agent.get(agent_id, 0) + milli
    return AgentEnergySplit(
        by_agent=dict(sorted(by_agent.items())),
        unattributed_millijoules=unattributed,
        total_millijoules=total,
        # An empty split has measured nothing; calling that "measured" would
        # assert a measurement that never happened.
        basis="measured" if all_measured and by_agent else "apportioned",
        estimated_millijoules=estimated,
    )


__all__ = [
    "RECEIPTS_FILE",
    "AgentEnergySplit",
    "EnergySamplesError",
    "attest_capsule",
    "attest_capsule_with_samples",
    "job_receipts",
    "joules_to_millijoules",
    "load_receipts",
    "load_receipts_strict",
    "split_receipts_by_agent",
    "write_receipts",
]
