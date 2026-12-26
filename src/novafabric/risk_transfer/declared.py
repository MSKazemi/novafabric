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
"""SLA and coverage records from the documents a caller declares (ADR-0170).

The parsed documents of ``nova insurance sla verify`` and ``coverage check``, checked
for unknown keys and turned into the records of :mod:`novafabric.risk_transfer.signals`.
Nothing here opens a file: the caller passes the parsed document and the bytes it came
from, whose digest binds the record to them.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from novafabric.risk_transfer._guard import (
    DeterminationFieldRejectedError,
    InvalidDecimalError,
    UnboundedFieldError,
)
from novafabric.risk_transfer.actuarial import InvalidReferenceError, digest_artifact
from novafabric.risk_transfer.signals import (
    CoverageTrigger,
    InconsistentComparisonError,
    SlaBreach,
    build_coverage_trigger,
    build_sla_breach,
)

__all__ = [
    "EXCLUSION_DOC_KEYS",
    "FACTS_DOC_KEYS",
    "IN_MISSION_BOUNDARY",
    "SLA_KEYS",
    "DeclaredInputError",
    "coverage_of_documents",
    "signal_record",
    "sla_breach_of_terms",
    "unknown_keys",
]

IN_MISSION_BOUNDARY: Final = (
    "Evidence supports, never determines, an insurance or legal outcome — "
    "NovaFabric does not assign fault, decide coverage, adjudicate a claim or pay out "
    "(ADR-0170)."
)

#: Keys each declared input document may carry (see the option help and the CLI reference).
SLA_KEYS: Final = frozenset({"metric", "operator", "threshold", "window", "unit"})
EXCLUSION_DOC_KEYS: Final = frozenset({"exclusions", "parametric_triggers"})
FACTS_DOC_KEYS: Final = frozenset({"trigger_facts", "observations"})

_REFUSALS: Final = (
    DeterminationFieldRejectedError,
    InconsistentComparisonError,
    InvalidDecimalError,
    InvalidReferenceError,
    UnboundedFieldError,
    TypeError,
)


class DeclaredInputError(ValueError):
    """A declared document cannot be used. The message can quote it."""


def unknown_keys(doc: dict[str, Any], allowed: frozenset[str], what: str) -> None:
    """Refuse a key the declared shape does not list.

    A misspelt key would otherwise be dropped and the record built without it:
    an exclusion set that matches nothing, a chain that is never written.
    """
    unknown = sorted(repr(key) for key in doc if key not in allowed)
    if unknown:
        raise DeclaredInputError(
            f"{what} has unknown key(s) {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )


def _listed(value: Any, name: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise DeclaredInputError(f"{name} must be a JSON list")
    return value


def sla_breach_of_terms(
    terms: Any, raw: bytes, *, observed: str, evidence_refs: Sequence[str] = ()
) -> SlaBreach:
    """Compare *observed* to the parsed SLA terms read from *raw* (NF-384).

    Raises:
        ValueError: :class:`DeclaredInputError` or a validation error of the record.
    """
    if not isinstance(terms, dict):
        raise DeclaredInputError("--sla must be a JSON object")
    unknown_keys(terms, SLA_KEYS, "--sla")
    try:
        return build_sla_breach(
            sla_ref=digest_artifact(raw),
            metric=terms.get("metric", ""),
            operator=terms.get("operator", ""),
            threshold=terms.get("threshold"),
            observed_value=observed,
            window=terms.get("window", ""),
            unit=terms.get("unit"),
            evidence_refs=list(evidence_refs),
        )
    except _REFUSALS as exc:
        raise DeclaredInputError(str(exc)) from exc


def coverage_of_documents(
    declared: Any, raw: bytes, observed: Any, *, event_kind: str
) -> CoverageTrigger:
    """Record the coverage-trigger facts of two parsed documents (NF-386).

    *raw* are the bytes *declared* was read from.

    Raises:
        ValueError: :class:`DeclaredInputError` or a validation error of the record.
    """
    if not isinstance(declared, dict) or not isinstance(observed, dict):
        raise DeclaredInputError("--exclusions and --facts must be JSON objects")
    unknown_keys(declared, EXCLUSION_DOC_KEYS, "--exclusions")
    unknown_keys(observed, FACTS_DOC_KEYS, "--facts")
    observations = observed.get("observations") or {}
    if not isinstance(observations, dict):
        raise DeclaredInputError("observations must be a JSON object")
    try:
        return build_coverage_trigger(
            covered_event_kind=event_kind,
            exclusion_set_ref=digest_artifact(raw),
            trigger_facts=_listed(observed.get("trigger_facts"), "trigger_facts"),
            declared_exclusions=_listed(declared.get("exclusions"), "exclusions"),
            parametric_terms=_listed(declared.get("parametric_triggers"), "parametric_triggers"),
            observations=observations,
        )
    except _REFUSALS as exc:
        raise DeclaredInputError(str(exc)) from exc


def signal_record(key: str, body: Any) -> dict[str, Any]:
    """What the two commands print with ``--json``, without the capsule's path."""
    return {key: body, "in_mission_boundary": IN_MISSION_BOUNDARY}
