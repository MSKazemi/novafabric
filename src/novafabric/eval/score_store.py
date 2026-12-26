"""Scores of a sealed capsule, kept outside it (experimental).

A seal covers a capsule's files, so nothing scored afterwards goes into the capsule: it
goes to a :class:`ScoreStore` under a :class:`ScoreKey`, the run id and the seal id. The
seal id is the SHA-256 of the signed payload (ADR-0251 §2), so a record belongs to those
sealed bytes and not to another capsule with the same run id. An unsealed capsule keeps its
own ``scores.jsonl``.

The one store today is :class:`FileScoreStore`, local files under
``$NOVAFABRIC_HOME/scores/<run_id>/<seal id>.jsonl``. A server-mode store is planned.

Readers use :func:`capsule_scores` (or :func:`scores_at` for a path a caller typed), writers
:func:`score_target` or :func:`append_capsule_score`. A writer verifies the seal first and
adds nothing under a broken one. A reader returns what there is
and attaches :func:`seal_findings`.

A writer that looks at the scores before it appends holds :func:`score_turn` across both.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleLinkError,
    make_capsule_dir,
    open_capsule_file_for_write,
    read_capsule_file,
    read_capsule_text,
)
from novafabric._capsule_incomplete import strict_append_refused
from novafabric._capsule_manifest import SEALED_ENVELOPE, CapsuleManifestError, signed_payload
from novafabric._paths import nova_home
from novafabric._safe_path import require_path_segment
from novafabric.capsule._manifest_write import is_sealed
from novafabric.capsule._unseal import kept_seal_names
from novafabric.capture._line_append import append_line
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    append_score,
    parse_scores,
    read_scores,
)

try:
    import fcntl
except ImportError:  # pragma: no cover -- Windows: no flock, so writers do not take turns
    fcntl = None  # type: ignore[assignment]

#: Longest wait, in seconds, for another writer of the same capsule's scores.
TURN_WAIT_S = 60.0

SCORE_STORE_DIRNAME = "scores"
_MAX_ENVELOPE_BYTES = 64 * 1024 * 1024
_OPERATION = "the score store"

logger = logging.getLogger(__name__)

#: The capsule directories whose turn this thread has: ``(st_dev, st_ino)``.
_held = threading.local()


class ScoreStoreError(ValueError):
    """The store cannot take this capsule's scores; nothing is written.

    ``public_message`` is what an HTTP route answers with: the message itself, unless it
    quotes a path or an error from below, which only the CLI and logs show.
    """

    def __init__(self, message: str, *, public_message: str | None = None) -> None:
        super().__init__(message)
        self.public_message = public_message or message


class ScoreSealBrokenError(ScoreStoreError):
    """The capsule's seal does not verify or could not be checked, so it takes no score.

    The message names the capsule directory and the reason code only, so it can go to a
    caller of the API as it is.
    """


class ScoreTurnBusyError(ScoreStoreError):
    """Another writer of the capsule's scores did not finish in time; nothing is written."""


@contextlib.contextmanager
def score_turn(capsule_dir: str | Path, *, wait_s: float | None = None) -> Iterator[None]:
    """One writer at a time looks at a capsule's scores and then appends to them.

    For a writer whose append depends on what is already there (a ``score_id`` that is
    there, an import that was made): without the turn, two at once both append. A writer
    that appends whatever is there needs none; each line is locked on its own.

    The turn is ``flock`` on the capsule directory, so no file is added to the capsule. A
    thread that has it may take it again. It is between writers on one filesystem, and not
    between two copies of a sealed capsule, which share their stored scores.

    There is no turn, and writers run as they would alone, so two at once can both append:
    on Windows; where the filesystem refuses ``flock``, which NFS does for a directory
    (an exclusive lock needs a file open for writing) and some Lustre mounts do; and where
    the directory cannot be opened, which the writer then reports itself.

    *wait_s* is the longest wait for the turn; ``None`` is :data:`TURN_WAIT_S`.

    Raises:
        ScoreTurnBusyError: another writer kept the turn for longer than that.
    """
    descriptor = None
    if fcntl is not None:
        with contextlib.suppress(OSError):
            descriptor = os.open(capsule_dir, os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY)
    if descriptor is None:
        yield
        return
    try:
        info = os.fstat(descriptor)
        key = (info.st_dev, info.st_ino)
        held: set[tuple[int, int]] = _held.__dict__.setdefault("directories", set())
        if key in held:  # flock on a second descriptor would wait for this thread
            yield
            return
        _wait_for_turn(descriptor, Path(capsule_dir), TURN_WAIT_S if wait_s is None else wait_s)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
    finally:
        os.close(descriptor)  # releases the lock


def _wait_for_turn(descriptor: int, capsule_dir: Path, wait_s: float) -> None:
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise ScoreTurnBusyError(
                    f"another writer of the scores of {capsule_dir} did not finish in time; "
                    "nothing was written",
                    public_message="another writer of this capsule's scores is running; retry",
                ) from None
            time.sleep(0.02)
        except OSError as exc:
            logger.warning(
                "no turn for the scores of %s (%s): do not write them from two places at once",
                capsule_dir.name,
                type(exc).__name__,
            )
            return


def broken_seal_message(capsule_dir: Path) -> str | None:
    """What to say about a seal that does not verify, or None for a valid or absent one.

    The verdict is the one ``nova verify`` would give; the text names the capsule directory
    and the reason code only.
    """
    from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415

    verdict = seal_verdict_for_reading(Path(capsule_dir))
    if verdict.coverage != "invalid":
        return None
    name = Path(capsule_dir).resolve().name
    return f"capsule {name}: seal verification failed (reason: {verdict.reason})"


def _score_refusal(capsule_dir: Path) -> str | None:
    """Why *capsule_dir* takes no new score, as :func:`broken_seal_message` words it.

    Also for a seal, or its removal, that this host's NovaSeal configuration keeps from being
    checked: a reader shows such a capsule, a writer does not add to it.
    """
    from novafabric.compliance.export._seal_guard import seal_verdict  # noqa: PLC0415

    verdict = seal_verdict(capsule_dir)
    if verdict.coverage != "invalid":
        return None
    failed = "seal verification failed"
    if verdict.reason == "seal_config_unusable":
        failed = (
            "its seal, or whether one was removed, could not be checked: the NovaSeal "
            "configuration here cannot be used"
        )
    return f"capsule {capsule_dir.resolve().name}: {failed} (reason: {verdict.reason})"


def seal_findings(capsule_dir: Path) -> list[dict[str, str]]:
    """The ``seal_invalid`` finding a reader attaches to what it returns; empty when none."""
    message = broken_seal_message(capsule_dir)
    return [] if message is None else [{"code": "seal_invalid", "message": message}]


@dataclass(frozen=True)
class ScoreKey:
    """What a stored score belongs to. Both parts come from capsule content.

    Raises:
        UnsafePathSegmentError: a part is not one path component (it has a separator or
            ``..``, is absolute, empty or too long), so no store may build a name from it.
    """

    run_id: str
    seal_id: str

    def __post_init__(self) -> None:
        require_path_segment(self.run_id, "run_id")
        require_path_segment(self.seal_id, "seal_id")


@runtime_checkable
class ScoreStore(Protocol):
    """Where the scores of sealed capsules are kept."""

    def read(self, key: ScoreKey) -> list[Score]:
        """The records under *key*, oldest first; ``ValueError`` when they cannot be read."""
        ...

    def append(self, key: ScoreKey, score: Score) -> None:
        """Add one record; ``ScoreStoreError`` when the store cannot take it safely."""
        ...

    def append_refused(self, key: ScoreKey) -> bool:
        """True when the records end in a partial one, so nothing may be added."""
        ...

    def delete(self, key: ScoreKey) -> None:
        """Remove the records under *key*. What cannot be removed is logged."""
        ...

    def revision(self, key: ScoreKey) -> str:
        """Changes whenever the records under *key* do; for caches."""
        ...

    def location(self, key: ScoreKey) -> str:
        """Where the records under *key* are, for messages."""
        ...


class FileScoreStore:
    """One JSONL file per key under ``<data_dir>/scores``.

    *data_dir* is opened by name (it may be a link the operator set); nothing below it is
    followed through a link.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)

    @staticmethod
    def _rel(key: ScoreKey) -> str:
        return f"{SCORE_STORE_DIRNAME}/{key.run_id}/{key.seal_id}.jsonl"

    def _path(self, key: ScoreKey) -> Path:
        return self.data_dir / self._rel(key)

    def location(self, key: ScoreKey) -> str:
        return str(self._path(key))

    def read(self, key: ScoreKey) -> list[Score]:
        path = self._path(key)
        try:
            text = read_capsule_text(
                self.data_dir, self._rel(key), operation=_OPERATION, errors="surrogateescape"
            )
        except FileNotFoundError:
            return []
        except CapsuleEntryError as exc:
            raise ValueError(f"{path}: not read: {exc}") from exc
        return parse_scores(text, path)

    def append(self, key: ScoreKey, score: Score) -> None:
        path = self._path(key)
        line = (score.model_dump_json(exclude_none=True) + "\n").encode("utf-8")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            for rel in (SCORE_STORE_DIRNAME, f"{SCORE_STORE_DIRNAME}/{key.run_id}"):
                make_capsule_dir(self.data_dir, rel, operation=_OPERATION)
            with open_capsule_file_for_write(
                self.data_dir, self._rel(key), mode="a", operation=_OPERATION
            ) as fh:
                append_line(fh, line, strict=True, name=path.name, path=path)
        except CapsuleLinkError as exc:
            raise ScoreStoreError(f"{exc}. Nothing was written.") from exc

    def append_refused(self, key: ScoreKey) -> bool:
        return strict_append_refused(self.data_dir, self._rel(key))

    def delete(self, key: ScoreKey) -> None:
        path = self._path(key)
        if os.path.islink(path.parent) or os.path.islink(path.parent.parent):
            logger.warning("stored scores left at %s: a directory above them is a link", path)
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("stored scores of a deleted capsule remain at %s: %s", path, exc)
            return
        with contextlib.suppress(OSError):  # not empty: another seal of the run has a log
            path.parent.rmdir()

    def revision(self, key: ScoreKey) -> str:
        try:
            info = os.lstat(self._path(key))
        except OSError:
            return "-"
        return f"{info.st_mtime_ns}:{info.st_size}"


def score_store(data_dir: Path | None = None) -> ScoreStore:
    """The one place the store is chosen: local files under *data_dir* or the home."""
    return FileScoreStore(nova_home() if data_dir is None else Path(data_dir))


def _key_for(capsule_dir: Path, envelope: str) -> ScoreKey | None:
    """The key for one envelope of *capsule_dir*, or None when it names none."""
    from novafabric.trust.novaseal.capsule_verify import derive_capsule_id  # noqa: PLC0415

    try:
        data = read_capsule_file(
            capsule_dir, envelope, operation=_OPERATION, max_bytes=_MAX_ENVELOPE_BYTES
        )
        run_id = signed_payload(data).get("run_id")
    except (OSError, CapsuleEntryError, CapsuleManifestError) as exc:
        logger.warning("no score store for %s: %s cannot be read: %s", capsule_dir, envelope, exc)
        return None
    try:
        # ScoreKey refuses a run id (capsule content) that is not one path component.
        return ScoreKey(run_id=str(run_id or ""), seal_id=derive_capsule_id(data) or "")
    except ValueError as exc:
        logger.warning("no score store for %s: %s: %s", capsule_dir, envelope, exc)
        return None


def stored_score_keys(capsule_dir: str | Path) -> list[ScoreKey]:
    """The keys that hold scores of *capsule_dir*, whether or not any are stored yet.

    One for the seal it carries and one for each seal that was renamed away (``nova
    redact``), so removing a seal does not hide what was scored under it.
    """
    capsule_dir = Path(capsule_dir)
    envelopes = [SEALED_ENVELOPE] if is_sealed(capsule_dir) else []
    envelopes += [f"{name}/manifest.dsse" for name in kept_seal_names(capsule_dir)]
    keys = [_key_for(capsule_dir, envelope) for envelope in envelopes]
    return list(dict.fromkeys(key for key in keys if key is not None))


def stored_score_files(capsule_dir: str | Path) -> tuple[Path, list[str]]:
    """The data directory, and the files in it that hold scores of *capsule_dir*.

    For a caller that holds them to a read limit before :func:`capsule_scores`; a file
    need not exist yet.
    """
    return nova_home(), [FileScoreStore._rel(key) for key in stored_score_keys(capsule_dir)]


def keys_removed_with(capsule_dir: Path, run_id: str | None = None) -> list[ScoreKey]:
    """The stored scores that go when *capsule_dir* is deleted; ask before removing it.

    Only those of the run the directory names (*run_id*, default its own name), so removing
    a copy kept under another name leaves the original's scores.
    """
    run_id = capsule_dir.name if run_id is None else run_id
    return [key for key in stored_score_keys(capsule_dir) if key.run_id == run_id]


def remove_stored_scores(keys: list[ScoreKey], data_dir: Path | None = None) -> None:
    """Delete the stored scores of a deleted capsule. What cannot be removed is logged."""
    store = score_store(data_dir)
    for key in keys:
        store.delete(key)


def capsule_scores(capsule_dir: str | Path, data_dir: Path | None = None) -> list[Score]:
    """Every score of a capsule: its own ``scores.jsonl``, then the store.

    Raises:
        ValueError: a log is linked, special or holds an unreadable record.
    """
    capsule_dir = Path(capsule_dir)
    scores = read_scores(capsule_dir / SCORES_FILENAME, capsule_member=True)
    store = score_store(data_dir)
    for key in stored_score_keys(capsule_dir):
        scores.extend(store.read(key))
    return scores


def names_capsule_log(path: Path) -> bool:
    """True when *path* is ``scores.jsonl`` of a capsule directory."""
    return path.name == SCORES_FILENAME and (path.parent / "capsule.yaml").is_file()


def scores_at(path: str | Path, data_dir: Path | None = None) -> list[Score]:
    """Scores named by a path a caller typed.

    A capsule directory or a capsule's ``scores.jsonl`` means all of that capsule's
    scores; anything else is read as a score file.
    """
    path = Path(path)
    if path.is_dir():
        return capsule_scores(path, data_dir)
    if names_capsule_log(path):
        return capsule_scores(path.parent, data_dir)
    return read_scores(path)


@dataclass(frozen=True)
class ScoreTarget:
    """Where the next score of one capsule goes: its own log, or the store."""

    capsule_log: Path | None
    store: ScoreStore
    key: ScoreKey | None

    @property
    def location(self) -> str:
        return str(self.capsule_log) if self.key is None else self.store.location(self.key)

    def append_refused(self) -> bool:
        if self.key is not None:
            return self.store.append_refused(self.key)
        assert self.capsule_log is not None
        return strict_append_refused(self.capsule_log.parent, self.capsule_log.name)

    def append(self, score: Score) -> None:
        if self.key is not None:
            self.store.append(self.key, score)
            return
        assert self.capsule_log is not None
        append_score(self.capsule_log, score)


def score_target(
    capsule_dir: str | Path, data_dir: Path | None = None, *, store_checked: bool = False
) -> ScoreTarget:
    """Where the next score of a capsule is written.

    A sealed capsule's seal is verified first: a broken one takes no score.
    *store_checked* says that the caller has read the stored scores as they are now.

    Raises:
        ScoreSealBrokenError: the capsule's seal does not verify, or could not be checked.
        ScoreStoreError: the seal names no run, or the store already holds the capsule's
            scores in a place that cannot be used.
    """
    capsule_dir = Path(capsule_dir)
    store = score_store(data_dir)
    # Asked before is_sealed: a removed seal is broken too, and leaves no .seal/.
    broken = _score_refusal(capsule_dir)
    if broken is not None:
        raise ScoreSealBrokenError(
            f"{broken}; nothing was written. Run `nova verify` on the capsule to list the problem."
        )
    if not is_sealed(capsule_dir):
        return ScoreTarget(capsule_dir / SCORES_FILENAME, store, None)
    key = _key_for(capsule_dir, SEALED_ENVELOPE)
    if key is None:
        raise ScoreStoreError(
            f"capsule {capsule_dir.name} is sealed and its seal cannot be read, so its "
            "scores have no place to go. Nothing was written."
        )
    try:
        if not store_checked:
            store.read(key)  # a linked or unreadable place is refused before any work
    except ValueError as exc:
        raise ScoreStoreError(
            f"{exc}. Nothing was written.",
            public_message=(
                f"the stored scores of sealed capsule {capsule_dir.name} cannot be read; "
                "nothing was written"
            ),
        ) from exc
    return ScoreTarget(None, store, key)


def append_capsule_score(
    capsule_dir: str | Path, score: Score, data_dir: Path | None = None
) -> str:
    """Append *score* where :func:`score_target` says, and return that location.

    Raises:
        ScoreStoreError: see :func:`score_target`.
    """
    target = score_target(capsule_dir, data_dir)
    target.append(score)
    return target.location
