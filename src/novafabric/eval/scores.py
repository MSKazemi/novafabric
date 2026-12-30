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

"""Unified evidence-grade ``Score`` record (NF-010, ADR-0099).

The evidence-grade reframe: *a score is not a number — it is a signed, replayable
record binding ``(value, evaluator-identity, subject-span-digest, verdict)`` into a
Run Capsule*. This module defines the additive, optional ``scores.jsonl`` capsule
file and its record model.

Design invariants (see ``the private design/spec/features/NF-002-010-signed-eval-cards.md``):

- **Additive-first (SPK-EVAL-1):** ``scores.jsonl`` is optional; a capsule without it
  stays valid. This module never mutates an existing capsule file other than the
  append-only score log.
- **Content-addressed:** ``subject`` and ``eval_card_digest`` are ``sha256:`` hashes,
  not names — a score is reproducible to the exact evaluator (eval card) and subject.
- **Zero-token by construction for non-judge scorers:** this module performs no model
  calls; ``heuristic``/``code`` scores are pure data.

The signed *eval card* that a score references lives in ``eval/card.py`` (NF-002).
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Container, Hashable, Iterable, Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from novafabric._capsule_fs import (
    CapsuleEntryError,
    open_capsule_member_for_write,
    read_capsule_text,
    replace_capsule_file,
)
from novafabric._capsule_incomplete import is_partial_record
from novafabric.capsule._manifest_write import SealedCapsuleError, sealed_capsule_protecting
from novafabric.capsule._relist import relisted
from novafabric.capture._line_append import append_line
from novafabric.capture._ulid import new_ulid

logger = logging.getLogger(__name__)

SCORE_SCHEMA_VERSION = "1.0.0"

#: Canonical name of the optional per-capsule score log.
SCORES_FILENAME = "scores.jsonl"

# ── Shared identity patterns (reuse capsule/envelope conventions) ─────────────
_ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


#: Longest part of a caller's value that a refusal quotes back.
ECHO_CHARS = 64


def cut_echo(value: str) -> str:
    """*value* as a refusal may quote it: cut after :data:`ECHO_CHARS` characters."""
    return value if len(value) <= ECHO_CHARS else value[:ECHO_CHARS] + "..."


class ScoreValueType(str, Enum):
    """The type of a score value (requirement 1)."""

    BOOLEAN = "boolean"
    CATEGORICAL = "categorical"
    NUMERIC = "numeric"


class ScoreSource(str, Enum):
    """Provenance of a score (requirement 1, NF-010).

    ``heuristic`` and ``code`` scorers run offline on stored capsules at zero token
    cost; only ``judge`` scorers may spend tokens, and only on sampled subjects.
    """

    HUMAN = "human"
    HEURISTIC = "heuristic"
    CODE = "code"
    JUDGE = "judge"


class SignificanceBlock(BaseModel):
    """Optional ADR-0080 significance context carried on a score (requirement 7).

    Every bound must be finite, for the reason ``Score`` refuses a non-finite
    ``value`` (review eval-02): JSON has no spelling for NaN or ±inf, pydantic
    writes them as ``null``, and a ``null`` ``ci_low`` fails every later read of
    the append-only ``scores.jsonl`` -- one bad submission made the whole log
    unreadable and refused every later submission to that capsule.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    method: str = Field(pattern=r"^(wilson|sprt)$")
    ci_low: float
    ci_high: float
    confidence: float = Field(ge=0.0, le=1.0)


#: How the ``evaluator_id`` of every score imported from an Inspect AI log starts.
INSPECT_EVALUATOR_PREFIX = "inspect-ai:"


def is_imported(external_ref: object, evaluator_id: object) -> bool:
    """:attr:`Score.imported` for the fields of a record read without the model."""
    return external_ref is not None or (
        isinstance(evaluator_id, str) and evaluator_id.startswith(INSPECT_EVALUATOR_PREFIX)
    )


class Score(BaseModel):
    """A single evidence-grade evaluation score (``scores.jsonl`` line).

    See ``schemas/score-v1.schema.json`` for the wire contract. Validation enforces
    the requirement-1/-2 invariants: ULID ids, ``sha256:`` content-addressed subject
    and eval-card digest, and value/value_type agreement.
    """

    model_config = ConfigDict(extra="forbid")

    score_id: str = Field(default_factory=new_ulid)
    subject: str
    subject_kind: str = "span"
    name: str = Field(min_length=1)
    # Order matters for pydantic smart-union: bool before float so JSON ``true``
    # does not coerce to ``1.0``; the after-validator is the authority regardless.
    value: bool | float | str
    value_type: ScoreValueType
    source: ScoreSource
    evaluator_id: str = Field(min_length=1)
    eval_card_digest: str
    significance: SignificanceBlock | None = None
    created_at: str = Field(default_factory=_now_iso)
    run_id: str | None = None
    #: ADR-0119 (additive, optional): the ``score_id`` of a prior record this score
    #: *corrects*. The prior record is never modified or removed — a correction is a
    #: new appended record that points at it. ``None`` for an original score.
    supersedes: str | None = None
    #: Additive, optional: the role the reviewer had, as the producer stated it
    #: (a keyed digest unless content is kept).
    reviewer_role: str | None = Field(default=None, min_length=1)
    #: Additive, optional: where the record came from, e.g. ``mlflow:<trace>/<assessment>``.
    external_ref: str | None = Field(default=None, min_length=1)
    #: Additive, optional: this record withdraws the one it ``supersedes``; neither
    #: counts. The value is a copy of the withdrawn one, kept so the line stays a Score.
    withdrawn: Literal[True] | None = None

    @property
    def imported(self) -> bool:
        """True when the record says it came from another tool.

        Its ``source`` is then that tool's word: ``human`` does not show that a person
        gave the score. An Inspect AI import sets no ``external_ref``; its evaluator says it.
        """
        return is_imported(self.external_ref, self.evaluator_id)

    @model_validator(mode="after")
    def _check(self) -> Score:
        if not _ULID_RE.match(self.score_id):
            raise ValueError(f"score_id is not a valid ULID: {cut_echo(self.score_id)!r}")
        if self.subject_kind not in ("span", "capsule"):
            raise ValueError(
                f"subject_kind must be 'span' or 'capsule', got {self.subject_kind!r}"
            )
        if not _SHA256_RE.match(self.subject):
            raise ValueError(f"subject must be a 'sha256:<hex>' digest: {self.subject!r}")
        if not _SHA256_RE.match(self.eval_card_digest):
            raise ValueError(
                f"eval_card_digest must be a 'sha256:<hex>' digest: {self.eval_card_digest!r}"
            )
        if self.run_id is not None and not _ULID_RE.match(self.run_id):
            raise ValueError(f"run_id is not a valid ULID: {self.run_id!r}")
        if self.supersedes is not None and not _ULID_RE.match(self.supersedes):
            raise ValueError(f"supersedes is not a valid ULID: {cut_echo(self.supersedes)!r}")
        if self.withdrawn and self.supersedes is None:
            raise ValueError("a withdrawn record must name the score it supersedes")
        # value/value_type agreement (requirement 1). bool is a subclass of int but
        # NOT of float, so these isinstance checks are mutually exclusive.
        if self.value_type is ScoreValueType.BOOLEAN and not isinstance(self.value, bool):
            raise ValueError("value_type 'boolean' requires a bool value")
        if self.value_type is ScoreValueType.CATEGORICAL and not isinstance(self.value, str):
            raise ValueError("value_type 'categorical' requires a string value")
        if self.value_type is ScoreValueType.NUMERIC and (
            isinstance(self.value, bool) or not isinstance(self.value, (int, float))
        ):
            raise ValueError("value_type 'numeric' requires a numeric (non-bool) value")
        # NaN and ±inf are not numbers a score can carry: JSON has no spelling for
        # them, pydantic writes them as ``null``, and that record then fails every
        # later read of the append-only log (review eval-02).
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError(f"a numeric score must be finite, got {self.value!r}")
        return self


def score_records(
    scores: Iterable[Score], source: ScoreSource | None = None
) -> list[dict[str, Any]]:
    """*scores*, only those of *source* when one is named, as ``--json`` writes them."""
    return [
        json.loads(s.model_dump_json(exclude_none=True))
        for s in scores
        if source is None or s.source is source
    ]


def imported_human_note(count: int) -> str:
    """What a report says about *count* human scores that were imported."""
    return (
        f"{count} human score(s) were imported from another tool; nothing shows that a "
        "person gave them"
    )


def score_caveats(records: Iterable[tuple[str, Hashable, object, bool]]) -> list[str]:
    """What a mean or a count over these scores does not say, one sentence each.

    *records* are ``(name, subject, value, imported human)``. Only scores of one name
    on one subject can disagree: values on different subjects measure different things.
    The sentences name metrics and counts, never an evaluator or a value.
    """
    values: dict[tuple[str, Hashable], set[object]] = {}
    imported = 0
    for name, subject, value, imported_human in records:
        values.setdefault((name, subject), set()).add(value)
        imported += imported_human
    differing: dict[str, int] = {}
    for (name, _), found in values.items():
        if len(found) > 1:
            differing[name] = differing.get(name, 0) + 1
    notes = [
        f"scores named {name!r} differ on the same subject in {count} case(s); a mean or a "
        "count does not say so, 'nova eval score list' shows each score"
        for name, count in sorted(differing.items())
    ]
    if imported:
        notes.append(imported_human_note(imported))
    return notes


def caveats_of(scores: Iterable[Score]) -> list[str]:
    """:func:`score_caveats` of records that all count."""
    return score_caveats(
        (s.name, s.subject, s.value, s.imported and s.source is ScoreSource.HUMAN)
        for s in scores
    )


def read_scores(path: str | Path, *, capsule_member: bool = False) -> list[Score]:
    """Read and validate every ``Score`` from a ``scores.jsonl`` file.

    Returns an empty list if the file does not exist (additive-first: a capsule
    without a score log is valid, requirement 3). Blank lines are skipped, and
    so is a final line with no newline that is not JSON: a partial record an
    interrupted append left behind (:func:`_skip_partial_final_line`). Any
    other line that is not a valid ``Score`` raises :class:`ValueError`.
    """
    p = Path(path)
    if capsule_member:
        # A capsule's own scores.jsonl: never through a link, never a FIFO.
        try:
            # surrogateescape: a record cut inside a multi-byte character is
            # judged as a line below, not as an undecodable file.
            text = read_capsule_text(
                p.parent, p.name, operation="reading scores", errors="surrogateescape"
            )
        except FileNotFoundError:
            return []
        except CapsuleEntryError as exc:
            raise ValueError(f"{p}: not read: {exc}") from exc
    elif not p.exists():
        return []
    else:
        text = p.read_text(encoding="utf-8", errors="surrogateescape")
    return parse_scores(text, p)


class ScoreRecordError(ValueError):
    """A line of a score log is not a score.

    The message quotes what is wrong in it; ``record`` is the file name only, for a
    caller that must not repeat what the log holds.
    """

    def __init__(self, message: str, *, record: str) -> None:
        super().__init__(message)
        self.record = record


def parse_scores(text: str, p: Path) -> list[Score]:
    """The records of score log *text*, read from *p* (named in errors)."""
    scores: list[Score] = []
    # Only "\n" ends a record: str.splitlines would also split inside a JSON
    # string at U+2028 / U+0085, which the JSON encoder writes unescaped.
    lines = text.split("\n")
    unterminated = lines[-1] != ""  # the final line has no newline after it
    for line_no, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            scores.append(Score.model_validate_json(line))
        except Exception as exc:  # noqa: BLE001 - re-raise with file context
            if unterminated and line_no == len(lines) and _skip_partial_final_line(p, line):
                continue
            raise ScoreRecordError(
                f"{p}:{line_no}: invalid Score record: {exc}", record=p.name
            ) from exc
    return scores


def _skip_partial_final_line(path: Path, line: str) -> bool:
    """True (and logged) when *line*, the log's unterminated final line, is a partial record.

    Every writer ends a record with a newline, and :func:`append_score` removes
    the bytes of an append that failed part way; a final line with no newline
    that is not JSON is what an append cut short some other way (its process
    killed mid-write) leaves behind. That record is lost, so it is skipped
    rather than making the whole log unreadable. Same rule as ``nova validate``
    (:func:`novafabric._capsule_incomplete.is_partial_record`).
    """
    if not is_partial_record(line):
        return False
    logger.warning("scores_partial_final_line_skipped", extra={"path": str(path)})
    return True


def iter_scores(path: str | Path) -> Iterator[Score]:
    """Stream ``Score`` records from a ``scores.jsonl`` file (memory-bounded)."""
    p = Path(path)
    if not p.exists():
        return
    with p.open("r", encoding="utf-8", errors="surrogateescape") as fh:
        for line_no, raw in enumerate(fh, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                record = Score.model_validate_json(line)
            except Exception as exc:  # noqa: BLE001
                # Only the final line can lack its newline: a partial record.
                if not raw.endswith(("\n", "\r")) and _skip_partial_final_line(p, line):
                    return
                raise ValueError(f"{p}:{line_no}: invalid Score record: {exc}") from exc
            yield record


def effective_scores(scores: Iterable[Score]) -> list[Score]:
    """*scores* without superseded and withdrawal records, in the given order.

    A correction (ADR-0119) is a new record whose ``supersedes`` names the
    ``score_id`` it replaces; the original stays in the append-only log for
    audit, but every aggregate, comparison and gate reads only the effective
    record. In a chain A <- B <- C only C remains. Callers wanting the full
    history read :func:`read_scores` directly.
    """
    records = list(scores)
    superseded = {s.supersedes for s in records if s.supersedes is not None}
    return [s for s in records if score_stands(s, superseded)]


def score_stands(score: Score, superseded: Container[str]) -> bool:
    """The rule of :func:`effective_scores` for one record, for a streaming reader.

    *superseded* is every ``supersedes`` of every record of the same capsule.
    """
    return score.score_id not in superseded and not score.withdrawn


def boolean_metric_outcomes(scores: Iterable[Score], metric: str) -> list[int]:
    """0/1 pass/fail outcomes for a boolean ``metric``, in the given order.

    A bridge for the ADR-0080 significance gate (NF-007): turns evidence-grade
    ``scores.jsonl`` records into the Bernoulli sequence the SPRT consumes. Scores whose
    ``name`` differs from *metric* are skipped; a matching non-boolean score is an error.
    A superseded record is replaced by its correction (:func:`effective_scores`).
    """
    outcomes: list[int] = []
    for score in effective_scores(scores):
        if score.name != metric:
            continue
        if score.value_type is not ScoreValueType.BOOLEAN:
            raise ValueError(
                f"metric {metric!r} score is not boolean (value_type={score.value_type.value})"
            )
        outcomes.append(1 if score.value else 0)
    return outcomes


def _refuse_sealed(score_log: Path) -> None:
    """Refuse a write that would change what a capsule's seal covers, wherever the path is."""
    capsule_dir = sealed_capsule_protecting(score_log)
    if capsule_dir is not None:
        raise SealedCapsuleError(
            f"capsule {capsule_dir} is sealed and the seal covers {score_log.name}; "
            "writing it would break the seal. Nothing was written."
        )
    from novafabric.capsule._manifest_write import say_uncovered  # noqa: PLC0415

    say_uncovered(score_log)


def append_score(path: str | Path, score: Score) -> None:
    """Append one ``Score`` as a JSONL line, creating the file if needed.

    *path* is usually ``<capsule>/scores.jsonl``. The file itself is opened
    ``O_NOFOLLOW | O_NONBLOCK``: a symlink or FIFO planted there is refused
    (:class:`~novafabric._capsule_fs.CapsuleLinkError` /
    :class:`~novafabric._capsule_fs.CapsuleSpecialFileError`), never written
    through, and a hard-linked file gets a private copy before the append. The
    parent directory may be a link the caller named.

    A log the capsule's seal covers is refused. One it does not cover may be
    written: it is reported as added after sealing.

    Raises:
        SealedCapsuleError: the seal covers the log; nothing is written.
    """
    p = Path(path)
    _refuse_sealed(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = (score.model_dump_json(exclude_none=True) + "\n").encode("utf-8")
    with (
        relisted(p),
        open_capsule_member_for_write(p, mode="a", operation="append_score") as fh,
    ):
        # Locked; a failed write (disk full) leaves no partial line behind, and a
        # log ending in a partial record is refused, never appended after (strict).
        append_line(fh, line, strict=True, name=p.name, path=p)


def write_scores(path: str | Path, scores: Iterable[Score]) -> None:
    """Write (overwrite) a ``scores.jsonl`` file from an iterable of scores.

    The file is replaced by an atomic rename, so a link or hard link at *path*
    is replaced, never written through.

    Raises:
        SealedCapsuleError: the seal covers the log; nothing is written.
    """
    p = Path(path)
    _refuse_sealed(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(s.model_dump_json(exclude_none=True) + "\n" for s in scores)
    with relisted(p):
        replace_capsule_file(p.parent, p.name, data.encode("utf-8"), operation="write_scores")
