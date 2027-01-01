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
- ``human_review_event`` — human oversight event present (Art.14): a decision in
  ``human_approvals.jsonl`` that NovaFabric recorded itself. A tool name, or a record
  stated by a sender, is listed apart in ``unverified_event_types`` and not counted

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
import sys
from collections.abc import Callable
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, BinaryIO

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleRequiredFileError,
    capsule_roots_held,
    check_capsule_root_pins,
    open_capsule_file,
    open_capsule_member_or_none,
    read_required_capsule_member,
)
from novafabric._capsule_incomplete import looks_damaged
from novafabric._utf8 import encodable
from novafabric.capture.events import approval_stated_by
from novafabric.compliance._retention import retention_ends
from novafabric.compliance.export._seal_guard import (
    ReportSeal,
    capture_incomplete_reason,
    report_view,
)
from novafabric.diff._engine import ComparisonTooLargeError, ReadLimits, _ReadBudget

#: Log-retention floor: Art. 19(1) (providers) and Art. 26(6) (deployers) — logs
#: under the party's control are kept "of at least six months".
LOG_RETENTION_FLOOR_MONTHS: int = 6
#: Art. 18(1): the provider keeps its *documentation* (technical documentation,
#: QMS records, notified-body decisions, EU declaration of conformity) for 10 years.
#: This is not a log obligation; provider mode applies it as an optional policy.
DOCUMENTATION_RETENTION_MONTHS: int = 120

_OPERATION = "compliance export"
_CHUNK = 1 << 20

#: Words what is over a limit, from the measure, the limit and the file.
OverLimit = Callable[[str, int, str], str]


def _say_over(measure: str, limit: int, name: str) -> str:
    return f"{name} is over the {measure} limit of {limit:,}"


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


def _is_review_decision(record: dict[str, Any]) -> bool:
    """Whether an approval record says a person decided.

    ``proposed`` asks for a review and ``bypassed`` skips it: neither is one.
    """
    return bool(record.get("approver_id")) and record.get("action") in ("approved", "rejected")


def _open_required(capsule_dir: Path, name: str) -> BinaryIO | None:
    """Capsule file *name*, open; ``None`` only when it is absent.

    As :func:`~novafabric._capsule_fs.read_required_capsule_file` refuses, for a
    file read a piece at a time.
    """
    try:
        return open_capsule_file(capsule_dir, name, operation=_OPERATION)
    except FileNotFoundError:
        return None
    except (CapsuleEntryError, OSError, ValueError) as exc:
        raise CapsuleRequiredFileError(
            f"{name} in capsule {capsule_dir} is present but cannot be used ({exc}); "
            f"{_OPERATION} refuses to produce a result without it. Replace it with "
            "a regular file or remove it, then try again.",
            rel=name,
            reason=str(exc),
        ) from exc


def _parsed_object(line: bytes) -> dict[str, Any] | None:
    """The JSON object on *line*; ``None`` when it holds none."""
    text = line.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        record = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def _any_record(
    capsule_dir: Path,
    name: str,
    matches: Callable[[dict[str, Any]], bool],
    limits: ReadLimits | None,
    say: OverLimit,
) -> tuple[bool, str | None]:
    """Whether a JSON object in *name* matches, and what was not examined.

    The file is read a line at a time. A line over *limits* is passed over; if no
    other line matches, the second value says which limit left it out.
    """
    handle = _open_required(capsule_dir, name)
    if handle is None:
        return False, None
    most = sys.maxsize if limits is None else limits.max_bytes
    size = -1 if most == sys.maxsize else most + 1
    skipped: str | None = None
    with handle:
        while line := handle.readline(size):
            if len(line) > most and not line.endswith(b"\n"):
                while line and not line.endswith(b"\n"):  # the rest of it, unkept
                    line = handle.readline(_CHUNK if most > _CHUNK else size)
                skipped = say("bytes", most, f"a line of {name}")
                continue
            if limits is not None:
                try:
                    _ReadBudget(limits).check_dropped_line(line)
                except ComparisonTooLargeError as exc:
                    skipped = say(exc.measure, exc.limit, f"a line of {name}")
                    continue
            # A lone carriage return ends a line too.
            for part in line.splitlines():
                record = _parsed_object(part)
                if record is not None and matches(record):
                    return True, None
    return False, skipped


def _input_classification(
    capsule_dir: Path, limits: ReadLimits | None, say: OverLimit
) -> tuple[bool, str | None]:
    """Whether ``evidence.json`` records an input classification, within *limits*."""
    path = capsule_dir / "evidence.json"
    handle = open_capsule_member_or_none(path, operation=_OPERATION)
    if handle is None:
        return False, None
    try:
        with handle:
            if limits is None:
                data = handle.read()
            else:
                size = os.fstat(handle.fileno()).st_size
                if size > limits.max_bytes:
                    return False, say("bytes", limits.max_bytes, path.name)
                data = handle.read(size)
                _ReadBudget(limits).check_line(data)
        evidence = json.loads(data.decode("utf-8", errors="replace"))
    except ComparisonTooLargeError as exc:
        return False, say(exc.measure, exc.limit, path.name)
    except (OSError, ValueError, RecursionError):
        return False, None
    return isinstance(evidence, dict) and bool(evidence.get("input_classification")), None


def infer_logging_event_types(
    meta: dict[str, Any],
    capsule_dir: Path,
    *,
    limits: ReadLimits | None = None,
    not_examined: list[str] | None = None,
    say: OverLimit = _say_over,
    unverified: list[dict[str, str]] | None = None,
) -> list[str]:
    """Map capsule content to Art.12 logging event type taxonomy.

    Args:
        meta: Parsed ``capsule.yaml`` dict.
        capsule_dir: Path to the capsule directory (for presence checks).
        limits: The most one line, or ``evidence.json``, may hold; ``None`` for no limit.
        not_examined: Filled with what *limits* left out, so that a missing event
            type is not read as absent.
        say: Words one entry of *not_examined*.
        unverified: Filled with event types the capsule only hints at, each with its
            ``basis``: ``tool_name`` or ``stated_by_sender``. They are not counted.

    Returns:
        List of logging event type strings, empty when the capsule records none of them.
    """
    types: list[str] = []

    # Every capsule with a timestamp represents an interaction
    if _parse_capsule_created_at(meta) is not None:
        types.append("interaction_timestamp")

    # A record in model-calls.jsonl → output_record; a line that does not parse
    # is evidence of no output. A stream that is present but
    # unusable (a link, FIFO, directory) raises CapsuleRequiredFileError: the
    # record would otherwise claim fewer event types than the run produced.
    answered, skipped_model = _any_record(
        capsule_dir, "model-calls.jsonl", lambda _call: True, limits, say
    )
    if answered:
        types.append("output_record")

    # A decision NovaFabric recorded in human_approvals.jsonl → human_review_event.
    reviewed, skipped_approval = _any_record(
        capsule_dir,
        "human_approvals.jsonl",
        lambda record: _is_review_decision(record) and approval_stated_by(record) is None,
        limits,
        say,
    )
    if reviewed:
        types.append("human_review_event")

    # A sender's statement, or a tool named like a review step, is a hint and no more.
    stated, _ = _any_record(
        capsule_dir,
        "human_approvals.jsonl",
        lambda record: _is_review_decision(record) and approval_stated_by(record) is not None,
        limits,
        say,
    )
    named, skipped_call = _any_record(
        capsule_dir,
        "tool-calls.jsonl",
        lambda call: _names_human_oversight(call.get("tool_name")),
        limits,
        say,
    )
    if unverified is not None:
        unverified.extend(
            {"event_type": "human_review_event", "basis": basis}
            for basis, found in (("stated_by_sender", stated), ("tool_name", named))
            if found
        )

    # evidence.json with input classification present → input_classification
    classified, skipped_evidence = _input_classification(capsule_dir, limits, say)
    if classified:
        types.append("input_classification")

    if not_examined is not None:
        skipped = (skipped_model, skipped_approval, skipped_call, skipped_evidence)
        not_examined.extend(note for note in skipped if note)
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


#: Most names of skipped directories a report lists; the count is of all of them.
SKIPPED_NAMES_SHOWN = 20


def skipped_summary(names: list[str], root: Path | None = None) -> dict[str, Any]:
    """What a report says of the directories the export left out for lack of a manifest.

    With *root*, the directory scanned, ``damaged`` names those of them that hold capsule
    records or a seal, or cannot be read; it is absent when none does.
    """
    damaged = [name for name in names if root is not None and looks_damaged(root / name)]
    return {
        "count": len(names),
        "names": names[:SKIPPED_NAMES_SHOWN],
        "reason": "no capsule.yaml",
        **(
            {"damaged": {"count": len(damaged), "names": damaged[:SKIPPED_NAMES_SHOWN]}}
            if damaged
            else {}
        ),
    }


class EuAiActExporter:
    """Scan capsule directories and produce Art.12 structured log export.

    Args:
        capsules_dir: Directory containing one subdirectory per capsule.
    """

    def __init__(
        self,
        capsules_dir: Path,
        *,
        limits: ReadLimits | None = None,
        say: OverLimit = _say_over,
    ) -> None:
        self._capsules_dir = capsules_dir
        self._limits = limits
        self._say = say

    def _manifest_text(self, manifest_path: Path) -> str | None:
        """The manifest, held to the manifest limit.

        Raises:
            ComparisonTooLargeError: it is over the limit; it was not read whole.
        """
        most = sys.maxsize if self._limits is None else self._limits.max_manifest_bytes
        if most == sys.maxsize:
            return read_required_capsule_member(manifest_path, operation=_OPERATION)
        handle = _open_required(manifest_path.parent, manifest_path.name)
        if handle is None:
            return None
        with handle:
            data = handle.read(most + 1)
        if len(data) > most:
            raise ComparisonTooLargeError("manifest_bytes", most)
        return data.decode("utf-8", errors="replace")

    def export(
        self,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
        *,
        skipped: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return Art.12 log event records for capsules within the date range.

        Args:
            from_dt: Inclusive lower bound (UTC).  ``None`` means no lower bound.
            to_dt: Inclusive upper bound (UTC).  ``None`` means now.
            skipped: Receives the name of each directory with no ``capsule.yaml``.
                It gets no record and has no date, so the date range does not apply.
                Hidden directories are NovaFabric's own working folders, not runs.

        Returns:
            List of dicts, one per capsule, with Art.12-required fields.
        """
        if to_dt is None:
            to_dt = datetime.now(tz=timezone.utc)

        records: list[dict[str, Any]] = []

        if not self._capsules_dir.exists():
            return records

        def add_record(capsule_dir: Path) -> None:
            manifest_path = capsule_dir / "capsule.yaml"
            # Present but unusable (a link, FIFO, directory) raises
            # CapsuleRequiredFileError: the Art.12 log never silently omits a run.
            try:
                manifest_text = self._manifest_text(manifest_path)
            except ComparisonTooLargeError as exc:
                records.append({
                    "run_id": capsule_dir.name,
                    "manifest_error": (
                        f"{self._say(exc.measure, exc.limit, 'capsule.yaml')} So this run "
                        "was not examined and its seal was not checked."
                    ),
                })
                return
            try:
                meta: dict[str, Any] = _bounded_yaml.safe_load(manifest_text or "") or {}
            except yaml.YAMLError:
                meta = None  # type: ignore[assignment]
            # A capture that stopped part way keeps the status it had reached, so
            # the record says it beside that status.
            reason = capture_incomplete_reason(capsule_dir)
            incomplete = {"capture_incomplete": reason} if reason else {}
            if not isinstance(meta, dict):
                # Listed, not dropped (review compliance-privacy-23): the run exists
                # but its manifest cannot be read, which an Art. 12 log must show.
                with report_view(capsule_dir) as (_view, seal):
                    records.append({
                        **_seal_labels(seal),
                        **incomplete,
                        "run_id": capsule_dir.name,
                        "manifest_error": "capsule.yaml is not a readable YAML mapping",
                    })
                return

            created_at = _parse_capsule_created_at(meta)
            if created_at is not None:
                if from_dt is not None and created_at < from_dt:
                    return
                if created_at > to_dt:
                    return

            # What the seal does not cover is not evidence of what was logged; a
            # broken seal is said on the record, which is still listed (ADR-0197 I-2).
            not_examined: list[str] = []
            unverified: list[dict[str, str]] = []
            with report_view(capsule_dir) as (view, seal):
                logging_event_types = infer_logging_event_types(
                    meta,
                    view,
                    limits=self._limits,
                    not_examined=not_examined,
                    say=self._say,
                    unverified=unverified,
                )
                pii_manifest = _presence(view, "redaction_manifest.json")

            # Anything else odd stays as it is, for _writable to report.
            run_id = meta.get("run_id")
            record = {
                **_seal_labels(seal),
                **incomplete,
                **({"not_examined": not_examined} if not_examined else {}),
                "run_id": capsule_dir.name if run_id in (None, "") else run_id,
                "created_at": meta.get("created_at"),
                "status": meta.get("status"),
                "logging_event_type": logging_event_types,
                **({"unverified_event_types": unverified} if unverified else {}),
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
            }
            records.append(_writable(record, capsule_dir.name))

        for capsule_dir in sorted(self._capsules_dir.iterdir()):
            # A scan never lists a linked entry (novafabric._capsule_fs).
            if capsule_dir.is_symlink() or not capsule_dir.is_dir():
                continue
            # Before the hold: nothing of it is read, and a closed one (lost+found) with
            # no manifest cannot be opened to be checked.
            if not os.path.lexists(capsule_dir / "capsule.yaml"):
                if skipped is not None and not capsule_dir.name.startswith("."):
                    skipped.append(capsule_dir.name)
                continue
            # One that changes while it is read fails the export: a record made from two
            # directories is not a log of a run, and leaving the run out is silent.
            with capsule_roots_held(capsule_dir):
                add_record(capsule_dir)
                check_capsule_root_pins(operation=_OPERATION)

        return records


def _writable(record: dict[str, Any], directory: str) -> dict[str, Any]:
    """*record* without what JSON cannot write (bytes, a surrogate, a number too long).

    The record names the fields it changed: an Art. 12 log does not alter one silently.
    """
    clean: dict[str, Any] = encodable(record)
    changed = [k for k, v in record.items() if clean[k] is not v and clean[k] != v]
    if changed:
        if "run_id" in changed:
            clean["run_id"] = directory
        clean["manifest_error"] = (
            f"capsule.yaml has a value that cannot be written ({', '.join(changed)})"
        )
    return clean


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
    return datetime.now(tz=timezone.utc) < retention_ends(capsule_created_at, retention_months)
