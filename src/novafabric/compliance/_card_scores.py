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
"""The ``scores`` block of the signed system card (ADR-0085).

A score log has no size limit, so each one is read a line at a time, twice: once for
what is superseded, once for the records that stand. Memory and the size of the card
are bounded by the limits below. What a limit leaves out of the card is counted in it;
a log that cannot be read within the limits is refused, never signed in part.
"""

from __future__ import annotations

import hashlib
import sys
from collections import Counter, deque
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, cast

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleRequiredFileError,
    open_capsule_file,
    read_capsule_file,
)
from novafabric._capsule_incomplete import is_partial_record
from novafabric._capsule_manifest import SEALED_ENVELOPE, signed_payload
from novafabric._lines import MAX_JSONL_LINE_BYTES, iter_bounded_lines
from novafabric.capsule._manifest_write import is_sealed
from novafabric.capsule._relist import listed_digests
from novafabric.eval.score_store import stored_score_files
from novafabric.eval.scores import SCORES_FILENAME, Score, ScoreSource, score_stands

#: Most score records written into a card: the last ones in log order.
MAX_LISTED_SCORES = 200
#: Most (name, value type) pairs summarised in a card.
MAX_SCORE_NAMES = 100
#: Most distinct values counted for one categorical score name.
MAX_CATEGORIES = 20
#: Longest string copied from a score into a card.
MAX_TEXT_CHARS = 256
#: Most corrected or withdrawn record ids held while a card is built.
MAX_SUPERSEDED = 100_000

_OPERATION = "compliance export"


class SystemCardError(ValueError):
    """The capsule cannot yield a truthful system card."""


class _Prefix:
    """The first *size* bytes of a log, hashed as they are read.

    The second pass is held to what the first one saw, so a record appended in between
    cannot change which records stand.
    """

    def __init__(self, handle: IO[bytes], size: int) -> None:
        self._handle = handle
        self._left = size
        self.size = 0
        self.digest = hashlib.sha256()

    def readline(self, most: int) -> bytes:
        raw = self._handle.readline(min(most, self._left))
        self._left -= len(raw)
        self.size += len(raw)
        self.digest.update(raw)
        return raw


@dataclass
class _Log:
    """One score log: the capsule's own ``scores.jsonl``, or one of the score store."""

    root: Path
    rel: str
    origin: str  # "capsule" | "score_store"
    where: str  # for a refusal; never holds anything read from a record
    size: int = sys.maxsize
    sha256: str | None = None  # None until read, and for a log that is not there
    partial: int = 0

    def records(self) -> Iterator[Score]:
        """Stream the records; sets ``size``, ``sha256`` and ``partial``.

        Read again, it yields the same bytes or raises.

        Raises:
            CapsuleRequiredFileError: the log is a link, a special file or unreadable.
            SystemCardError: a line is not a Score, is over the line limit, or the log
                was rewritten between two reads.
        """
        self.partial = 0
        try:
            with open_capsule_file(self.root, self.rel, operation=_OPERATION) as handle:
                prefix = _Prefix(handle, self.size)
                lines = iter_bounded_lines(cast("IO[bytes]", prefix), MAX_JSONL_LINE_BYTES)
                for number, raw in lines:
                    score = self._record(number, raw)
                    if score is not None:
                        yield score
        except FileNotFoundError:
            if self.sha256 is not None:
                raise self._changed() from None
            return
        except (CapsuleEntryError, OSError) as exc:
            raise CapsuleRequiredFileError(
                f"{self.where} is present but cannot be used ({type(exc).__name__}); "
                f"{_OPERATION} refuses to produce a result without it",
                rel=self.rel,
                reason=type(exc).__name__,
            ) from exc
        digest = "sha256:" + prefix.digest.hexdigest()
        if self.sha256 is not None and digest != self.sha256:
            raise self._changed()
        self.size, self.sha256 = prefix.size, digest

    def _changed(self) -> SystemCardError:
        return SystemCardError(f"{self.where} changed while it was read; nothing was signed")

    def _record(self, number: int, raw: bytes | None) -> Score | None:
        if raw is None:
            raise SystemCardError(
                f"{self.where} line {number} is over {MAX_JSONL_LINE_BYTES} bytes; "
                "refusing to sign a card that may omit a score"
            )
        text = raw.decode("utf-8", "surrogateescape").strip()
        if not text:
            return None
        try:
            return Score.model_validate_json(text)
        except Exception:  # noqa: BLE001 - any invalid record is one refusal
            # As every score reader: an unterminated final line that is not JSON is
            # what an append cut short leaves. The card counts it.
            if not raw.endswith(b"\n") and is_partial_record(text):
                self.partial += 1
                return None
            # No cause attached: the parser's message quotes the record.
            raise SystemCardError(
                f"{self.where} line {number} is not a valid Score record; "
                "refusing to sign a card that may omit a score"
            ) from None


def _short(text: str) -> str:
    """*text*, or its start and a digest that keeps two long strings apart."""
    if len(text) <= MAX_TEXT_CHARS:
        return text
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{text[:MAX_TEXT_CHARS]}… [cut, sha256:{digest[:16]}]"


def _entry(score: Score, origin: str, coverage: str) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "score_id": score.score_id,
        "name": _short(score.name),
        "value": _short(score.value) if isinstance(score.value, str) else score.value,
        "value_type": score.value_type.value,
        "source": score.source.value,
        "evaluator_id": _short(score.evaluator_id),
        "subject": score.subject,
        "subject_kind": score.subject_kind,
        "eval_card_digest": score.eval_card_digest,
        "created_at": _short(score.created_at),
        "origin": origin,
        "coverage": coverage,
        "imported": score.imported,
    }
    if score.run_id is not None:
        entry["run_id"] = score.run_id
    if score.supersedes is not None:
        entry["supersedes"] = score.supersedes
    if score.significance is not None:
        entry["significance"] = score.significance.model_dump(mode="json")
    return entry


class _Summary:
    """Counts over every record that stands, listed in the card or not."""

    def __init__(self) -> None:
        self.effective = 0
        self.imported_human = 0
        self.not_summarized = 0
        self.coverage: Counter[str] = Counter()
        self.names: dict[tuple[str, str], dict[str, Any]] = {}
        self.entries: deque[dict[str, Any]] = deque(maxlen=MAX_LISTED_SCORES)

    def add(self, score: Score, origin: str, coverage: str) -> None:
        self.effective += 1
        self.coverage[coverage] += 1
        self.imported_human += score.imported and score.source is ScoreSource.HUMAN
        self.entries.append(_entry(score, origin, coverage))
        key = (_short(score.name), score.value_type.value)
        group = self.names.get(key)
        if group is None:
            if len(self.names) >= MAX_SCORE_NAMES:
                self.not_summarized += 1
                return
            group = self.names[key] = {
                "name": key[0],
                "value_type": key[1],
                "count": 0,
                "coverage": {},
            }
        group["count"] += 1
        group["coverage"][coverage] = group["coverage"].get(coverage, 0) + 1
        value = score.value
        if isinstance(value, bool):
            group.setdefault("true", 0)
            group.setdefault("false", 0)
            group["true" if value else "false"] += 1
        elif isinstance(value, str):
            values = group.setdefault("values", {})
            group.setdefault("other_values", 0)
            label = _short(value)
            if label in values or len(values) < MAX_CATEGORIES:
                values[label] = values.get(label, 0) + 1
            else:
                group["other_values"] += 1
        else:
            # No mean: a sum of finite numbers can be infinite, which JSON cannot hold.
            group["min"] = min(group.get("min", value), value)
            group["max"] = max(group.get("max", value), value)


def _capsule_log_state(view: Path, sha256: str | None) -> str:
    """What covers the capsule's own ``scores.jsonl``, whose bytes read were *sha256*.

    ``sealed`` only for the bytes the seal's digest list names; ``listed_digest`` is
    the unsigned list of an unsealed capsule's ``capsule.yaml``. *view* is the sealed
    view, so the envelope read here is the one that was checked.
    """
    sealed = is_sealed(view)
    if sealed:
        envelope = read_capsule_file(
            view, SEALED_ENVELOPE, operation=_OPERATION, max_bytes=64 * 1024 * 1024
        )
        digests = signed_payload(envelope).get("evidence_digests")
        entry = digests.get(SCORES_FILENAME) if isinstance(digests, dict) else None
        expected = entry.get("sha256") if isinstance(entry, dict) else None
    else:
        expected = listed_digests(view).get(SCORES_FILENAME)
    if sha256 is None:
        return "absent" if expected is None else "missing"
    if expected is None:
        return "not_covered"
    if expected != sha256:
        return "digest_mismatch"
    return "sealed" if sealed else "listed_digest"


def card_scores(capsule_dir: Path, view: Path) -> dict[str, Any] | None:
    """The run's scores for a system card, or ``None`` when none was recorded.

    The capsule's own ``scores.jsonl``, then the score store. *capsule_dir* is the
    capsule itself, so a score added after sealing is listed as not covered; *view* is
    the capsule as its seal covers it, already checked. Withdrawn and superseded
    records do not count (:func:`~novafabric.eval.scores.effective_scores`).

    Raises:
        CapsuleRequiredFileError: a score log is there and cannot be used.
        SystemCardError: a score log holds a line that is no Score, or is over a limit.
    """
    own = _Log(capsule_dir, SCORES_FILENAME, "capsule", f"{capsule_dir}/{SCORES_FILENAME}")
    home, names = stored_score_files(capsule_dir)
    logs = [own] + [
        _Log(home, name, "score_store", f"the stored score log {name}") for name in names
    ]

    superseded: set[str] = set()
    total = 0
    for log in logs:
        for score in log.records():
            total += 1
            if score.supersedes is not None:
                superseded.add(score.supersedes)
                if len(superseded) > MAX_SUPERSEDED:
                    raise SystemCardError(
                        f"the scores of {capsule_dir} correct or withdraw over "
                        f"{MAX_SUPERSEDED} records; refusing to sign a card without "
                        "knowing which scores stand"
                    )
    partial = sum(log.partial for log in logs)

    state = _capsule_log_state(view, own.sha256)
    if not total and not partial and state not in ("missing", "digest_mismatch"):
        return None

    summary = _Summary()
    for log in logs:
        if log.sha256 is None:
            continue
        # The store is outside the capsule, so no seal and no digest list covers it.
        coverage = state if log is own else "not_covered"
        for score in log.records():
            if score_stands(score, superseded):
                summary.add(score, log.origin, coverage)

    return {
        "effective": summary.effective,
        "set_aside": total - summary.effective,
        "partial_records_skipped": partial,
        "capsule_log": state,
        "coverage": dict(summary.coverage),
        "imported_human": summary.imported_human,
        "by_name": [summary.names[key] for key in sorted(summary.names)],
        "not_summarized": summary.not_summarized,
        "entries": list(summary.entries),
        "not_listed": summary.effective - len(summary.entries),
    }
