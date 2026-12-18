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
"""EU AI Act Article 12 compliance mode (ADR-0076).

Provides:
- ``EuAiActConfig`` — reads NOVA_EUAIACT_HIGH_RISK / NOVA_EUAIACT_PROVIDER env vars.
- ``EuAiActExporter`` — scans capsule directories and emits structured Art.12 log events.
- ``infer_logging_event_types()`` — maps capsule content to Art.12 logging event type taxonomy.

Logging event-type taxonomy. These names are NovaFabric's own; the AI Act does not
define event types (Art. 12(2) sets the purposes logging serves, not a list):
- ``interaction_timestamp`` — AI system was invoked
- ``input_classification`` — input risk classification event present
- ``output_record`` — AI system output hash / classification recorded
- ``human_review_event`` — human oversight event present (Art.14)

Retention:
- Log floor: 6 months for providers (Art. 19(1)) and deployers (Art. 26(6)) alike —
  "at least six months", unless other Union or national law provides otherwise.
- Documentation horizon (provider mode, ``NOVA_EUAIACT_PROVIDER=true``): 10 years.
  Art. 18(1) sets it for the provider's *documentation* (technical documentation,
  QMS records, EU declaration of conformity), not for logs. Provider mode applies it
  to capsules as an optional policy — useful where a capsule or Evidence Bundle is
  kept as part of the technical documentation — and reports it separately from the
  log floor.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_capsule_member_or_none, read_required_capsule_member
from novafabric.compliance.export._seal_guard import ReportSeal, report_view

#: Log-retention floor: Art. 19(1) (providers) and Art. 26(6) (deployers) — logs
#: under the party's control are kept "of at least six months".
LOG_RETENTION_FLOOR_MONTHS: int = 6
#: Art. 18(1): the provider keeps its *documentation* (technical documentation,
#: QMS records, notified-body decisions, EU declaration of conformity) for 10 years.
#: This is not a log obligation; provider mode applies it as an optional policy.
DOCUMENTATION_RETENTION_MONTHS: int = 120


class EuAiActConfig:
    """Read-once config from environment for Art.12 compliance mode.

    Attributes:
        high_risk: Whether the operator has declared high-risk classification.
        provider_mode: Whether the provider-mode 10-year documentation horizon is
            applied to capsules as policy.
        log_retention_floor_months: The AI Act's log-retention floor, 6 months
            (Art. 19(1) / Art. 26(6)), in both modes.
        documentation_retention_months: 120 (Art. 18(1) documentation horizon) in
            provider mode, else ``None``.
        retention_months: The retention NovaFabric applies to capsules: the log
            floor, or the documentation horizon in provider mode (unchanged values,
            6 / 120).
    """

    def __init__(self) -> None:
        self.high_risk: bool = os.environ.get("NOVA_EUAIACT_HIGH_RISK", "").lower() in (
            "1", "true", "yes"
        )
        self.provider_mode: bool = os.environ.get("NOVA_EUAIACT_PROVIDER", "").lower() in (
            "1", "true", "yes"
        )
        self.log_retention_floor_months: int = LOG_RETENTION_FLOOR_MONTHS
        self.documentation_retention_months: int | None = (
            DOCUMENTATION_RETENTION_MONTHS if self.provider_mode else None
        )
        self.retention_months: int = (
            self.documentation_retention_months or self.log_retention_floor_months
        )


#: Words that, next to ``human`` in a tool name, name a human-oversight step.
_OVERSIGHT_WORDS = frozenset({
    "approval", "approve", "ask", "confirm", "confirmation", "escalate", "escalation",
    "feedback", "handoff", "help", "input", "intervention", "loop", "oversight", "review",
    "reviewer", "transfer", "verification", "verify",
})


def _names_human_oversight(tool_name: object) -> bool:
    """Whether *tool_name* names a human-oversight step.

    Whole words only (``snake_case``, ``kebab-case`` or ``camelCase``): the tool is
    called ``human``, or has the word ``human`` and an oversight word. A substring
    test counted ``humanize_text`` as a human review of the run.
    """
    if not isinstance(tool_name, str):
        return False
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", tool_name)]
    return words == ["human"] or ("human" in words and not _OVERSIGHT_WORDS.isdisjoint(words))


def infer_logging_event_types(meta: dict[str, Any], capsule_dir: Path) -> list[str]:
    """Map capsule content to Art.12 logging event type taxonomy.

    Args:
        meta: Parsed ``capsule.yaml`` dict.
        capsule_dir: Path to the capsule directory (for presence checks).

    Returns:
        List of logging event type strings, empty when the capsule records none of them.
    """
    types: list[str] = []

    # Every capsule with a timestamp represents an interaction
    if _parse_capsule_created_at(meta) is not None:
        types.append("interaction_timestamp")

    # model-calls.jsonl present → output_record. A stream that is present but
    # unusable (a link, FIFO, directory) raises CapsuleRequiredFileError: the
    # record would otherwise claim fewer event types than the run produced.
    model_calls_text = read_required_capsule_member(
        capsule_dir / "model-calls.jsonl", operation="compliance export"
    )
    if model_calls_text is not None and any(
        line.strip() for line in model_calls_text.splitlines()
    ):
        types.append("output_record")

    # tool-calls.jsonl with a human-oversight tool present → human_review_event
    tool_calls_text = read_required_capsule_member(
        capsule_dir / "tool-calls.jsonl", operation="compliance export"
    )
    for raw in (tool_calls_text or "").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            call = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(call, dict) and _names_human_oversight(call.get("tool_name")):
            types.append("human_review_event")
            break

    # evidence.json with input classification present → input_classification
    evidence_path = capsule_dir / "evidence.json"
    if evidence_path.exists():
        try:
            capsule_text = (
                read_capsule_member_or_none(evidence_path, operation="compliance export") or ""
            )
            evidence = json.loads(capsule_text)
            if isinstance(evidence, dict) and evidence.get("input_classification"):
                types.append("input_classification")
        except (OSError, json.JSONDecodeError):
            pass

    return types


def _parse_capsule_created_at(meta: dict[str, Any]) -> datetime | None:
    raw = meta.get("created_at")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).rstrip("Z"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def parse_range_bound(value: str, *, end: bool = False) -> datetime:
    """Parse an ISO 8601 ``--from`` / ``--to`` value into a UTC instant.

    A time without an offset is UTC; an explicit offset is converted. A date without a time
    means the whole day, so with ``end=True`` it is that day's last microsecond.

    Raises:
        ValueError: *value* is not an ISO 8601 date or datetime, or its offset puts it
            outside the years a datetime can hold.
    """
    text = value.rstrip("Z")
    try:
        day = date.fromisoformat(text)
    except ValueError:
        parsed = datetime.fromisoformat(text)
    else:
        parsed = datetime.combine(day, time.max if end else time.min)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError(f"date is out of range once converted to UTC: {value!r}") from exc


class EuAiActExporter:
    """Scan capsule directories and produce Art.12 structured log export.

    Args:
        capsules_dir: Directory containing one subdirectory per capsule.
    """

    def __init__(self, capsules_dir: Path) -> None:
        self._capsules_dir = capsules_dir

    def export(
        self,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return Art.12 log event records for capsules within the date range.

        Args:
            from_dt: Inclusive lower bound (UTC).  ``None`` means no lower bound.
            to_dt: Inclusive upper bound (UTC).  ``None`` means now.

        Returns:
            List of dicts, one per capsule, with Art.12-required fields.
        """
        if to_dt is None:
            to_dt = datetime.now(tz=timezone.utc)

        records: list[dict[str, Any]] = []

        if not self._capsules_dir.exists():
            return records

        for capsule_dir in sorted(self._capsules_dir.iterdir()):
            # A scan never lists a linked entry (novafabric._capsule_fs).
            if capsule_dir.is_symlink() or not capsule_dir.is_dir():
                continue
            manifest_path = capsule_dir / "capsule.yaml"
            if not os.path.lexists(manifest_path):
                continue
            # Present but unusable (a link, FIFO, directory) raises
            # CapsuleRequiredFileError: the Art.12 log never silently omits a run.
            manifest_text = read_required_capsule_member(
                manifest_path, operation="compliance export"
            )
            try:
                meta: dict[str, Any] = _bounded_yaml.safe_load(manifest_text or "") or {}
            except yaml.YAMLError:
                meta = None  # type: ignore[assignment]
            if not isinstance(meta, dict):
                # Listed, not dropped (review compliance-privacy-23): the run exists
                # but its manifest cannot be read, which an Art. 12 log must show.
                with report_view(capsule_dir) as (_view, seal):
                    records.append({
                        **_seal_labels(seal),
                        "run_id": capsule_dir.name,
                        "manifest_error": "capsule.yaml is not a readable YAML mapping",
                    })
                continue

            created_at = _parse_capsule_created_at(meta)
            if created_at is not None:
                if from_dt is not None and created_at < from_dt:
                    continue
                if created_at > to_dt:
                    continue

            # What the seal does not cover is not evidence of what was logged; a
            # broken seal is said on the record, which is still listed (ADR-0197 I-2).
            with report_view(capsule_dir) as (view, seal):
                logging_event_types = infer_logging_event_types(meta, view)
                pii_manifest = _presence(view, "redaction_manifest.json")

            records.append({
                **_seal_labels(seal),
                "run_id": meta.get("run_id", capsule_dir.name),
                "created_at": meta.get("created_at"),
                "status": meta.get("status"),
                "logging_event_type": logging_event_types,
                "model_call_count": meta.get("model_call_count", 0),
                "tool_call_count": meta.get("tool_call_count", 0),
                "novafabric_version": meta.get("novafabric_version"),
                # Facts, never a verdict (review compliance-privacy-10): this block
                # declared every run "art12_compliant: true" whatever it recorded,
                # and "pii_redacted" from the secret scanner's proof, which is not
                # PII redaction.
                "euaiact_compliance": {
                    "logging_event_types": logging_event_types,
                    "secret_redaction_proof": _claim(_proof_presence(capsule_dir), seal),
                    "pii_redaction_manifest": _claim(pii_manifest, seal),
                },
            })

        return records


def _seal_labels(seal: ReportSeal) -> dict[str, str]:
    """What a record says first about its capsule's seal; nothing when it is sound."""
    labels = seal.fields()
    if seal.broken:
        labels["evidence_source"] = "unverifiable"
    return labels


def _claim(state: str, seal: ReportSeal) -> str:
    """Nothing is "present" or "absent" on the word of a capsule whose seal fails."""
    return "unverifiable" if seal.broken and state != "not_covered_by_seal" else state


def _presence(capsule_dir: Path, name: str) -> str:
    """``"present"`` when *name* is a regular file in the capsule, else ``"absent"``."""
    target = capsule_dir / name
    return "present" if target.is_file() and not target.is_symlink() else "absent"


def _proof_presence(capsule_dir: Path) -> str:
    """:func:`_presence` of the redaction proof; a proof the seal omits says so."""
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        redaction_proof_not_covered,
    )

    state = _presence(capsule_dir, "redaction-proof.json")
    if state == "present" and redaction_proof_not_covered(capsule_dir):
        return "not_covered_by_seal"
    return state


def is_within_retention(capsule_created_at: datetime, retention_months: int) -> bool:
    """Return ``True`` if the capsule is still within the log-retention window.

    The AI Act's log floor is :data:`LOG_RETENTION_FLOOR_MONTHS` (Art. 19(1) /
    Art. 26(6)); a caller may pass a longer policy window.

    Used by ``nova pii erase`` to gate GDPR erasure requests under Art.17(3)(b).
    """
    floor_dt = datetime.now(tz=timezone.utc) - timedelta(days=retention_months * 30)
    return capsule_created_at >= floor_dt
