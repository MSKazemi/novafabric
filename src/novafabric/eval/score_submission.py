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

"""External score-submission core (ADR-0119) — one validation seam, three surfaces.

This module is the **shared validation core** behind the ADR-0119 submission
surfaces: the public SDK function (:mod:`novafabric.scores`), the ``nova score
submit`` CLI, and the optional server REST endpoints. It ingests an
*externally-computed* evaluation score into a target Run Capsule's append-only
``scores.jsonl`` via the existing :func:`novafabric.eval.scores.append_score` —
it never runs an evaluator and performs no model call.

Validation invariants (spec ``the private design/spec/score-submission-api-v0.md``,
fail-closed — on any rejection **nothing is written**):

1. **Well-formed** — all shipped :class:`~novafabric.eval.scores.Score`
   invariants hold (:class:`SubmissionInvalidError` otherwise).
2. **Config-valid** — if an ADR-0117 :class:`~novafabric.eval.score_config.ScoreConfig`
   governs the score's ``name``, the value must satisfy it
   (:class:`~novafabric.eval.score_config.ScoreConfigViolation` otherwise); no
   matching config ⇒ accepted with ``config_bound=False``.
3. **Attributed** — a non-empty ``evaluator_id`` (enforced by the ``Score`` model);
   server surfaces additionally bind the authenticated principal.
4. **Subject exists** — the ``subject`` digest must be anchored in the target
   capsule (:class:`SubjectNotFoundError` otherwise; see :func:`capsule_known_digests`).
   A capsule whose digests cannot be computed without following a link (or
   opening a file swapped for a FIFO) is refused with :class:`CapsuleUnusableError`.
5. **Append-only** — a correction is a *new* record whose ``supersedes`` names a
   ``score_id`` already present in the same log, with the same ``name`` and
   ``subject`` as the correction (:class:`SupersedesNotFoundError` otherwise); no
   line is ever mutated.
6. **Idempotent** — re-submitting an existing ``score_id`` with an identical body
   (``created_at`` excluded — it defaults to submission time) is a no-op returning
   the stored record; a differing body is an idempotency-key collision
   (:class:`IdempotencyConflictError`).

Submissions into one capsule take turns (:func:`~novafabric.eval.score_store.score_turn`,
which says where there is none), so rules 5 and 6 hold for two at once.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from novafabric._capsule_fs import (
    CapsuleEntryError,
    read_capsule_file,
    read_capsule_text_or_none,
)
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.capture._line_append import (
    LOCK_WAIT_S,
    StreamLockBusyError,
    StrictAppendRefusedError,
)
from novafabric.eval.score_config import ScoreConfig, validate_score_against_config
from novafabric.eval.score_config_catalog import find_config_for_score
from novafabric.eval.score_store import (
    ScoreSealBrokenError,
    ScoreStoreError,
    ScoreTarget,
    ScoreTurnBusyError,
    capsule_scores,
    score_store,
    score_target,
    score_turn,
    stored_score_files,
    stored_score_keys,
)
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    SignificanceBlock,
    cut_echo,
)

__all__ = [
    "CapsuleNotFoundError",
    "CapsuleSealBrokenError",
    "CapsuleSealedError",
    "CapsuleUnusableError",
    "IdempotencyConflictError",
    "ScoreSubmissionError",
    "ScoreSubmissionRequest",
    "SubjectNotFoundError",
    "SubmissionInvalidError",
    "SubmitResult",
    "SupersedesNotFoundError",
    "capsule_known_digests",
    "submit",
    "submit_request",
    "submission_turn",
]

_SHA256_HEX_RE = re.compile(r"sha256:[0-9a-f]{64}")

#: Top-level capsule evidence files scanned for recorded ``sha256:`` digests
#: (bounded: one read per file, no recursion into inputs/ or outputs/).
EVIDENCE_GLOBS = ("*.jsonl", "*.json", "*.yaml", "*.lock")


def evidence_files(capsule_dir: Path) -> list[str]:
    """The capsule files a submission reads whole, for a caller with a read limit."""
    return sorted({p.name for glob in EVIDENCE_GLOBS for p in capsule_dir.glob(glob)})


# ── Errors (named, mapped to transport codes by the callers) ──────────────────


class ScoreSubmissionError(Exception):
    """Base class for score-submission rejections. Nothing was written.

    ``public_message`` is what an HTTP route answers with: the message itself, unless
    it quotes a server path or an error from below, which only the CLI and logs show.
    """

    def __init__(self, message: str, *, public_message: str | None = None) -> None:
        super().__init__(message)
        self.public_message = public_message or message


class CapsuleNotFoundError(ScoreSubmissionError):
    """The target capsule directory does not exist / has no ``capsule.yaml`` (404)."""


class CapsuleUnusableError(ScoreSubmissionError):
    """The capsule holds a symlink, a file swapped for a FIFO or device, or a
    score log that cannot take another record (422).

    Its Merkle roots cannot be computed without following the link, so no
    subject can be checked against it and nothing is written.
    """


#: Seconds a caller is told to wait (``Retry-After``) after :class:`ScoresStreamBusyError`.
RETRY_AFTER_S = max(1, math.ceil(LOCK_WAIT_S))

#: Longest wait for another writer's turn over HTTP: the wait holds a worker thread, and
#: the caller is told to come back. The CLI and the SDK wait ``score_store.TURN_WAIT_S``.
HTTP_TURN_WAIT_S = 3.0


class ScoresStreamBusyError(CapsuleUnusableError):
    """Another writer held ``scores.jsonl``'s lock or turn past the bounded wait (temporary).

    Nothing was written; the same submission can be retried
    (:data:`RETRY_AFTER_S`). The HTTP routes answer 503 with ``Retry-After``; as
    a :class:`CapsuleUnusableError` it keeps that error's CLI exit code (2).
    """


class CapsuleSealedError(CapsuleUnusableError):
    """The capsule's seal covers ``scores.jsonl``; writing it would break the seal.

    As a :class:`CapsuleUnusableError` it keeps that error's CLI exit code and
    HTTP status.
    """


class CapsuleSealBrokenError(CapsuleSealedError):
    """The capsule carries a ``.seal`` that does not verify (409).

    As a :class:`CapsuleUnusableError` it keeps that error's CLI exit code.
    """


class SubmissionInvalidError(ScoreSubmissionError):
    """The submitted record is malformed — a shipped ``Score`` invariant fails (400)."""


class SubjectNotFoundError(ScoreSubmissionError):
    """The ``subject`` digest is not anchored in the target capsule (404)."""


class SupersedesNotFoundError(ScoreSubmissionError):
    """``supersedes`` references a ``score_id`` absent from the target log, or a
    record of another ``name`` or ``subject`` than the correction (422)."""


class IdempotencyConflictError(ScoreSubmissionError):
    """``score_id`` reuse with a *different* body — idempotency-key collision (409)."""


# ── Request / result models ───────────────────────────────────────────────────


class ScoreSubmissionRequest(BaseModel):
    """The submission envelope (POST body / SDK argument shape).

    Wire contract: ``schemas/score-submission-request.schema.json``. Unknown keys
    are rejected (closed schema).
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    value: bool | float | str
    value_type: ScoreValueType
    source: ScoreSource
    evaluator_id: str = Field(min_length=1)
    subject: str
    subject_kind: str = "span"
    eval_card_digest: str
    score_id: str | None = None
    supersedes: str | None = None
    run_id: str | None = None
    significance: SignificanceBlock | None = None
    created_at: str | None = None


class SubmitResult(BaseModel):
    """Outcome of an accepted submission (spec ``SubmitResult``).

    ``idempotent_replay`` — the ``score_id`` already existed with an identical
    body; the stored record is returned and no second line was appended.
    ``config_bound`` — a matching ADR-0117 ``ScoreConfig`` governed (and
    validated) the value; ``False`` means the score was accepted unvalidated.
    """

    model_config = ConfigDict(extra="forbid")

    score: Score
    idempotent_replay: bool
    config_bound: bool


# ── Subject anchoring ─────────────────────────────────────────────────────────


def capsule_known_digests(capsule_dir: str | Path) -> set[str]:
    """The ``sha256:`` digests a submission subject may reference in *capsule_dir*.

    A subject "exists in the target capsule" (spec Rule 4) when it is one of:

    - the capsule's **annotation-stable digest** (Merkle root excluding the
      annotation streams — stable across successive score/comment appends);
    - the capsule's current full Merkle root (``capsule_merkle_root``);
    - the digest of ``capsule.yaml`` (the manifest subject stamped by capture);
    - any digest **recorded in the capsule's top-level evidence files**
      (``*.jsonl`` / ``*.json`` / ``*.yaml`` / ``*.lock``) — e.g. a span digest
      stamped by a producer, or the subject of a prior score.

    Bounded, read-only: each top-level evidence file is read once.
    """
    from novafabric.eval.annotation_store import annotation_subject_digest  # noqa: PLC0415
    from novafabric.evidence.merkle import ROOT_VERSIONS, capsule_merkle_root  # noqa: PLC0415

    root = Path(capsule_dir)
    digests: set[str] = {
        annotation_subject_digest(root),
        # every root construction, so a subject recorded before ADR-0310 still resolves
        *(capsule_merkle_root(root, version=v) for v in ROOT_VERSIONS),
        "sha256:"
        + hashlib.sha256(
            read_capsule_file(root, "capsule.yaml", operation="score submission")
        ).hexdigest(),
    }
    for pattern in EVIDENCE_GLOBS:
        for path in sorted(root.glob(pattern)):
            # Never through a link or into a FIFO (novafabric._capsule_fs).
            text = read_capsule_text_or_none(
                root, path.name, operation="score submission", errors="ignore"
            )
            if text is None:
                continue
            digests.update(_SHA256_HEX_RE.findall(text))
    store = score_store()
    for key in stored_score_keys(root):  # subjects of scores written after the seal
        for stored in store.read(key):
            digests.update(_SHA256_HEX_RE.findall(stored.model_dump_json()))
    return digests


# ── Core submission ───────────────────────────────────────────────────────────


def _body_key(score: Score) -> dict[str, Any]:
    """The idempotency comparison body: every field except ``created_at``.

    ``created_at`` defaults to submission time, so a CI job that re-submits the
    same record (same client-minted ``score_id``) must not be defeated by the
    receipt timestamp.
    """
    return score.model_dump(mode="json", exclude={"created_at"}, exclude_none=True)


class SeenScores:
    """The scores of one capsule, kept between the submissions of one import.

    Give the same object to each :func:`submit_request`. The logs are read again only
    after somebody else changed one, so the duplicate rule sees their records too.
    """

    def __init__(self, capsule_dir: str | Path) -> None:
        self._root = Path(capsule_dir)
        self._by_id: dict[str, Score] = {}
        self._state: dict[Path, tuple[int, int]] | None = None
        #: Subjects that a score written here names. The capsule was checked for each, and
        #: now holds a record that names it, so rule 4 need not hash the capsule again.
        self.written_subjects: set[str] = set()

    def _state_now(self) -> dict[Path, tuple[int, int]] | None:
        """Size and time of each log (absent: 0, 0), or None when that cannot be told."""
        state = {}
        try:
            home, stored = stored_score_files(self._root)
            for path in (self._root / SCORES_FILENAME, *(home / name for name in stored)):
                try:
                    info = os.lstat(path)
                except FileNotFoundError:
                    state[path] = (0, 0)
                else:
                    state[path] = (info.st_size, info.st_mtime_ns)
        except OSError:
            return None
        return state

    def is_current(self) -> bool:
        return self._state is not None and self._state == self._state_now()

    def read(self) -> dict[str, Score]:
        """Every score by id, the oldest record of each. Raises as ``capsule_scores`` does."""
        if not self.is_current():
            self._state = None
            state = self._state_now()  # before the read: a later change is then noticed
            by_id: dict[str, Score] = {}
            for score in capsule_scores(self._root):
                by_id.setdefault(score.score_id, score)
            self._by_id, self._state = by_id, state
        return self._by_id

    def added(self, score: Score) -> None:
        """Note the append of *score*; read again unless it is all that changed."""
        self.written_subjects.add(score.subject)
        before, now = self._state, self._state_now()
        self._state = None
        if before is None or now is None or before.keys() != now.keys():
            return
        changed = [path for path in now if now[path] != before[path]]
        line = score.model_dump_json(exclude_none=True)
        if len(changed) == 1:
            grown = now[changed[0]][0] - before[changed[0]][0]
            if grown == len(line.encode("utf-8")) + 1:
                self._by_id.setdefault(score.score_id, Score.model_validate_json(line))
                self._state = now


@contextmanager
def submission_turn(capsule_dir: str | Path, *, wait_s: float | None = None) -> Iterator[None]:
    """:func:`~novafabric.eval.score_store.score_turn`, refused as a submission is.

    For an import that decides what to submit from the scores it read.

    Raises:
        ScoresStreamBusyError: another writer did not finish in time.
    """
    try:
        with score_turn(capsule_dir, wait_s=wait_s):
            yield
    except ScoreTurnBusyError as exc:
        raise ScoresStreamBusyError(
            str(exc), public_message=f"{SCORES_FILENAME} is busy; retry the submission"
        ) from exc


def submit_request(
    capsule_dir: str | Path,
    request: ScoreSubmissionRequest,
    *,
    db_path: Path | None = None,
    seen: SeenScores | None = None,
    turn_wait_s: float | None = None,
) -> SubmitResult:
    """Validate *request* against *capsule_dir* and append it (the shared core).

    Runs the spec's six validation rules in order; on any rejection **nothing is
    written**. ``db_path`` targets the registry SQLite DB holding ADR-0117 score
    configs (``None`` = the default registry). *seen* saves reading the scores again for
    each request of an import. *turn_wait_s* bounds the wait for another writer of the
    same capsule (``None``: as :func:`~novafabric.eval.score_store.score_turn` waits).
    """
    root = Path(capsule_dir)
    seen = SeenScores(root) if seen is None else seen
    if not root.is_dir() or not (root / "capsule.yaml").exists():
        raise CapsuleNotFoundError(
            f"capsule not found: {root}", public_message="capsule not found"
        )

    # Rule 1 — well-formed Score (shipped invariants). ``exclude_none`` lets the
    # Score defaults mint a fresh ULID / receipt timestamp for omitted fields.
    try:
        score = Score(**request.model_dump(exclude_none=True))
        # A lone surrogate passes as ``str`` and fails only when the line is written.
        score.model_dump_json()
    except (ValidationError, ValueError) as exc:
        raise SubmissionInvalidError(f"invalid score: {exc}") from exc

    # Looked up and appended in one turn: two at once would both find nothing.
    with submission_turn(root, wait_s=turn_wait_s):
        return _append_once(root, score, db_path, seen)


def _append_once(
    root: Path, score: Score, db_path: Path | None, seen: SeenScores
) -> SubmitResult:
    """Rules 2 to 6 and the append, in the caller's turn."""
    # A sealed capsule's score goes to the score store; unknown when its seal
    # cannot be read, which refuses below, after the replay check.
    try:
        destination: ScoreTarget | None = score_target(root, store_checked=seen.is_current())
        no_place = shown = ""
    except ScoreSealBrokenError as exc:  # before any read: not even a replay is answered
        raise CapsuleSealBrokenError(str(exc)) from exc
    except ScoreStoreError as exc:
        destination, no_place, shown = None, str(exc), exc.public_message
    try:
        existing = seen.read()
    except ValueError as exc:  # a record no reader accepts (e.g. a pre-fix NaN, eval-02)
        raise CapsuleUnusableError(
            f"{SCORES_FILENAME} holds an unreadable record; nothing was written: {exc}",
            public_message=f"{SCORES_FILENAME} holds an unreadable record; nothing was written",
        ) from exc
    except OSError as exc:  # unreadable log (EACCES, EIO): unknown, never "no scores"
        raise _io_unusable(exc, SCORES_FILENAME, "cannot be read") from exc
    # read_scores skips a partial final record (an append cut short); the strict
    # append refuses to follow one, so refuse up front (the same rule).
    if destination is not None and destination.append_refused():
        raise CapsuleUnusableError(
            f"{SCORES_FILENAME}: the last line is a partial record (an earlier append "
            "was cut short) or cannot be checked; nothing was written"
        )

    # Rule 6 — idempotency by score_id.
    prior = existing.get(score.score_id)
    if prior is not None:
        if _body_key(prior) == _body_key(score):
            governing = find_config_for_score(score.name, db_path=db_path)
            return SubmitResult(
                score=prior, idempotent_replay=True, config_bound=governing is not None
            )
        raise IdempotencyConflictError(
            f"score_id {score.score_id} already exists with a different body; "
            "mint a new score_id for a genuinely different score"
        )

    # After the replay check: re-submitting a stored record writes nothing.
    if destination is None:
        raise CapsuleSealedError(no_place, public_message=shown)

    # Rule 5 — a correction must point at a record present in the same log, and
    # correct that record: same metric name, same subject. Every reader drops the
    # record a correction supersedes, so one under another name or subject would
    # silently remove the original from every aggregate and gate.
    if score.supersedes is not None:
        target = existing.get(score.supersedes)
        if target is None:
            raise SupersedesNotFoundError(
                f"supersedes references score_id {cut_echo(score.supersedes)!r}, "
                f"which is not present among the scores of capsule {root}",
                public_message=(
                    f"supersedes references score_id {cut_echo(score.supersedes)!r}, "
                    f"which is not present in this capsule's {SCORES_FILENAME}"
                ),
            )
        if target.name != score.name or target.subject != score.subject:
            raise SupersedesNotFoundError(
                f"supersedes references score_id {cut_echo(score.supersedes)!r}, which "
                f"scores {cut_echo(target.name)!r} on {target.subject}; a correction must "
                f"keep the name and subject of the record it corrects (got "
                f"{cut_echo(score.name)!r} on {score.subject})"
            )

    # Rule 4 — the subject must be anchored to captured evidence. A capsule
    # whose roots would have to follow a link is refused, never checked
    # against a root computed over fewer files.
    try:
        known = seen.written_subjects
        if score.subject not in known:
            known = capsule_known_digests(root)
    except CapsuleEntryError as exc:
        raise CapsuleUnusableError(
            f"capsule {root.name} cannot be checked: {exc}",
            public_message=(
                f"capsule {root.name} cannot be checked: it holds a link or a special "
                "file, which is never followed; nothing was written"
            ),
        ) from exc
    except OSError as exc:  # e.g. an unreadable capsule.yaml or evidence file
        raise _io_unusable(exc, "a capsule file", "cannot be read to check the subject") from exc
    if score.subject not in known:
        raise SubjectNotFoundError(
            f"subject {score.subject} is not a span/capsule digest of capsule {root.name}"
        )

    # Rule 2 — config-valid (ADR-0117); raises ScoreConfigViolation on violation.
    config: ScoreConfig | None = find_config_for_score(score.name, db_path=db_path)
    if config is not None:
        validate_score_against_config(score, config)

    try:
        destination.append(score)
    except StreamLockBusyError as exc:  # temporary: another writer holds the lock
        raise ScoresStreamBusyError(
            str(exc), public_message=f"{SCORES_FILENAME} is busy; retry the submission"
        ) from exc
    except SealedCapsuleError as exc:  # sealed since the check above
        raise CapsuleSealedError(
            str(exc),
            public_message=(
                f"capsule {root.name} was sealed while the score was being written. "
                "Nothing was written; submit it again."
            ),
        ) from exc
    except ScoreStoreError as exc:  # the store's place changed since the check above
        raise CapsuleUnusableError(
            str(exc), public_message="the score store cannot take the score; nothing was written"
        ) from exc
    except StrictAppendRefusedError as exc:  # cut short since the check above
        raise CapsuleUnusableError(
            str(exc),
            public_message=f"{SCORES_FILENAME} cannot take another record; nothing was written",
        ) from exc
    except OSError as exc:  # ENOSPC, EACCES, EIO; append_line leaves no partial line
        raise _io_unusable(exc, SCORES_FILENAME, "the append failed") from exc
    seen.added(score)
    return SubmitResult(score=score, idempotent_replay=False, config_bound=config is not None)


def _io_unusable(exc: OSError, fallback: str, what: str) -> CapsuleUnusableError:
    """A :class:`CapsuleUnusableError` for an I/O failure, naming the file, never its path.

    The message travels into API responses and the audit log, so it carries the
    file's base name and the OS reason (``strerror``), not ``str(exc)``, which
    holds the absolute path of the capsule on the server.
    """
    raw = exc.filename
    name = Path(os.fsdecode(raw)).name if isinstance(raw, (str, bytes)) and raw else fallback
    reason = exc.strerror or type(exc).__name__
    return CapsuleUnusableError(f"{name}: {what}: {reason}; the score was not recorded")


def submit(
    capsule_dir: str | Path,
    *,
    name: str,
    value: bool | float | str,
    value_type: ScoreValueType | str,
    evaluator_id: str,
    subject: str,
    source: ScoreSource | str = "code",
    eval_card_digest: str | None = None,
    subject_kind: str = "span",
    supersedes: str | None = None,
    score_id: str | None = None,
    run_id: str | None = None,
    significance: SignificanceBlock | None = None,
    db_path: Path | None = None,
) -> SubmitResult:
    """Submit one externally-computed score into *capsule_dir* (ADR-0119 D1 SDK).

    The documented, stable wrapper over :func:`submit_request` — constructs the
    submission envelope, runs the validation rules, and on success appends exactly
    one ``Score`` line via the existing append-only writer. Works offline with no
    server; performs no model call.
    """
    if eval_card_digest is None:
        raise SubmissionInvalidError(
            "eval_card_digest is required: a score must reference the eval card "
            "(sha256:<hex>) that defines its evaluator"
        )
    try:
        request = ScoreSubmissionRequest(
            name=name,
            value=value,
            value_type=ScoreValueType(value_type),
            source=ScoreSource(source),
            evaluator_id=evaluator_id,
            subject=subject,
            subject_kind=subject_kind,
            eval_card_digest=eval_card_digest,
            score_id=score_id,
            supersedes=supersedes,
            run_id=run_id,
            significance=significance,
        )
    except (ValidationError, ValueError) as exc:
        raise SubmissionInvalidError(f"invalid submission: {exc}") from exc
    return submit_request(capsule_dir, request, db_path=db_path)
