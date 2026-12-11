"""Responsible-AI scorecard (ADR-0158 D4 / NF-262, first slice).

The scorecard records **presence/coverage of evidence per RAI dimension** — each cell is
``supported`` / ``partial`` / ``unsupported`` / ``not_applicable`` — and **never a numeric
"responsibility score"** (ADR-0158 I-4). NovaFabric applies no threshold (no 4/5 rule) and assigns
no fair/unfair or pass/fail label; a cell only records whether evidence for that dimension exists.

This first slice is the pure coverage projection over supplied per-dimension evidence refs. The
collector that discovers those refs from sealed evidence (disaggregated fairness stats, declared
WCAG/EN-301-549 conformance, energy receipts, …) is a documented follow-on.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import Enum

from pydantic import BaseModel

from novafabric.compliance.export._refs import require_known_names, require_str_list
from novafabric.compliance.export.provenance import EvidenceSource, source_for_status

#: Coverage states denoting a checked gap (dimension applicable, no evidence) → unverifiable.
_RAI_GAP_STATES = frozenset({"unsupported"})

#: The Responsible-AI dimensions, in fixed order.
RAI_DIMENSIONS: tuple[str, ...] = (
    "fairness",
    "transparency",
    "accountability",
    "privacy",
    "safety_robustness",
    "human_oversight",
    "accessibility",
    "sustainability",
)


class CellCoverage(str, Enum):
    supported = "supported"  # evidence present
    partial = "partial"  # some evidence, declared incomplete
    unsupported = "unsupported"  # applicable but no evidence
    not_applicable = "not_applicable"  # declared N/A for this system


class ScorecardCell(BaseModel):
    dimension: str
    coverage: CellCoverage
    evidence_refs: list[str] = []
    evidence_source: EvidenceSource | None = None  # ADR-0197 provenance marker (I-1)
    # Intentionally NO score/rating/grade field — coverage, never a responsibility score.


class RAIScorecard(BaseModel):
    cells: list[ScorecardCell]
    summary: dict[str, int]  # counts per coverage state
    # Intentionally NO numeric responsibility score (ADR-0158 I-4).


def build_rai_scorecard(
    evidence: Mapping[str, list[str]] = {},
    *,
    not_applicable: Iterable[str] = (),
    partial: Iterable[str] = (),
) -> RAIScorecard:
    """Build the coverage scorecard from per-dimension evidence refs.

    A dimension declared ``not_applicable`` wins over any evidence; otherwise a dimension with
    refs is ``supported`` (or ``partial`` if flagged), and a dimension with no refs is
    ``unsupported``. Nothing is scored or graded.

    Raises:
        ValueError: ``evidence`` is not a mapping, a dimension's refs, ``not_applicable``
            or ``partial`` is not a list of non-empty strings, or one of the three names
            something that is not a dimension.
    """
    if not isinstance(evidence, Mapping):
        raise ValueError("evidence must be a mapping of dimension to a list of refs")
    na_set = set(require_str_list("not_applicable", not_applicable))
    partial_set = set(require_str_list("partial", partial))
    require_known_names("evidence", evidence, RAI_DIMENSIONS)
    require_known_names("not_applicable", na_set, RAI_DIMENSIONS)
    require_known_names("partial", partial_set, RAI_DIMENSIONS)

    cells: list[ScorecardCell] = []
    for dim in RAI_DIMENSIONS:
        refs = require_str_list(f"evidence.{dim}", evidence.get(dim, []))
        if dim in na_set:
            coverage = CellCoverage.not_applicable
            refs = []
        elif refs:
            coverage = CellCoverage.partial if dim in partial_set else CellCoverage.supported
        else:
            coverage = CellCoverage.unsupported
        cells.append(ScorecardCell(
            dimension=dim, coverage=coverage, evidence_refs=refs,
            evidence_source=source_for_status(coverage.value, gap_states=_RAI_GAP_STATES),
        ))

    summary = {state.value: 0 for state in CellCoverage}
    for cell in cells:
        summary[cell.coverage.value] += 1
    return RAIScorecard(cells=cells, summary=summary)
