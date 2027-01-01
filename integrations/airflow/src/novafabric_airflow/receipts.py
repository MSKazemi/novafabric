"""Detached correlation receipts: which capsule belongs to which task attempt.

No Airflow import and no NovaFabric import.

A receipt is a small JSON file outside the capsule; the capsule is only read.
The store is append-only, one directory per attempt, and a file name is derived
from the attempt and the capsule digest. So a repeated delivery changes nothing,
and receipts that arrive out of order cannot overwrite each other.

Source trust: a stored receipt is unsigned and everything in it is
``self-reported``, both the scheduler's identity fields and the digest.
:func:`check_receipt` answers ``verified`` when the capsule on disk has that
digest. It says nothing about who ran the task or who wrote the receipt.

Writing is fail-open: :func:`record` never raises.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from novafabric_airflow.evidence import Attempt, Loop, without_unknown

log = logging.getLogger(__name__)

#: A key of the manifest's top level: PyYAML indents every line that is inside a value.
_STARTED_RE = re.compile(r"""^created_at: (["']?)([0-9T:.Z+-]+)\1[ \t]*$""", re.M)

SCHEMA_VERSION = "0.2.0"
#: Before ``deployment`` existed.
_FIRST_VERSION = "0.1.0"
#: Only for an attempt in a task loop, so that a copy of this package from before
#: ``loop`` existed still reads every other receipt.
_LOOP_VERSION = "0.3.0"
SELF_REPORTED = "self-reported"
VERIFIED = "verified"
MISMATCH = "mismatch"
UNAVAILABLE = "unavailable"

MAX_ID_CHARS = 250  # the width of Airflow's identifier columns
_MAX_RECEIPT_BYTES = 64 * 1024
_MAX_PATH_CHARS = 4096  # PATH_MAX on Linux
_MAX_TIME_CHARS = 40
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_CHUNK = 1 << 20
#: Appended to a capsule after sealing; they must not change its digest.
_ANNOTATION_FILES = frozenset({"scores.jsonl", "comments.jsonl"})
_RUN_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class Receipt:
    """One claim that a task attempt produced the capsule with this digest."""

    schema_version: str
    receipt_id: str
    dag_id: str
    dag_run_id: str
    task_id: str
    map_index: int
    try_number: int
    capsule_run_id: str
    capsule_path: str
    """Relative to the capsule root."""
    capsule_digest: str
    identity_trust: str
    digest_trust: str
    recorded_at: str
    deployment: str | None = None
    """None means unknown: it is not equal to any name."""
    loop: Loop | None = None
    """None means outside a task loop, or that the position is not known."""

    @property
    def attempt(self) -> Attempt:
        return Attempt(
            self.dag_id, self.dag_run_id, self.task_id, self.map_index, self.try_number,
            self.deployment, self.loop,
        )


@dataclass(frozen=True)
class Loaded:
    """What the store holds for one task instance."""

    receipts: tuple[Receipt, ...]
    """Ordered by loop iteration, rerun and try number, not by arrival."""
    rejected: int
    """Files that are not a well-formed receipt of the attempt they are filed under."""
    conflicting_tries: tuple[int, ...]
    """Try numbers with more than one capsule at one position (see :func:`conflicts`).
    None of them is preferred. Two iterations of a task loop are two positions."""
    shared_capsules: tuple[str, ...] = ()
    """Capsule run ids that a receipt of another task instance also claims."""
    unknown_deployment: tuple[Receipt, ...] = ()
    """Receipts with the same ids that may or may not be of this deployment, because
    only one of the receipt and the caller names one. Not in ``receipts``."""


def capsule_digest(capsule_dir: str | Path) -> str:
    """The digest NovaFabric itself gives the capsule (RFC 6962 shape, v2 leaves).

    Repeated here because NovaFabric may live in another environment; a test
    holds the two equal. A symbolic link is refused, never followed, and special
    files are left out unopened.
    """
    root = Path(capsule_dir)
    files: list[tuple[list[str], Path]] = []

    def fail(error: OSError) -> None:
        raise error

    for parent, dirs, names in os.walk(root, onerror=fail):
        for name in [*dirs, *names]:
            path = Path(parent) / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise ValueError("the capsule holds a symbolic link")
            if stat.S_ISREG(mode) and name not in _ANNOTATION_FILES:
                files.append((list(path.relative_to(root).parts), path))
    leaves = [_leaf("/".join(parts), path) for parts, path in sorted(files)]
    return "sha256:" + _tree(leaves).hex()


def _leaf(relative: str, path: Path) -> bytes:
    content = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            content.update(chunk)
    name = relative.encode("utf-8")
    return hashlib.sha256(
        b"\x02" + len(name).to_bytes(4, "big") + name + content.digest()
    ).digest()


def _tree(leaves: list[bytes]) -> bytes:
    if len(leaves) < 2:
        return leaves[0] if leaves else hashlib.sha256(b"").digest()
    middle = 1
    while middle * 2 < len(leaves):
        middle *= 2
    return hashlib.sha256(
        b"\x01" + _tree(leaves[:middle]) + _tree(leaves[middle:])
    ).digest()


def _receipt_id(attempt: Attempt, run_id: str, digest: str) -> str:
    encoded = json.dumps([attempt.identity(), run_id, digest], sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _valid_attempt(attempt: Attempt) -> bool:
    ids = [attempt.dag_id, attempt.dag_run_id, attempt.task_id]
    if attempt.deployment is not None:
        ids.append(attempt.deployment)
    return (
        all(isinstance(v, str) and 0 < len(v) <= MAX_ID_CHARS for v in ids)
        and type(attempt.map_index) is int
        and attempt.map_index >= -1
        and type(attempt.try_number) is int
        and attempt.try_number >= 0
        and (attempt.loop is None or attempt.loop.is_valid())
    )


def record(
    attempt: Attempt, capsule_dir: str, capsule_root: str, receipt_root: str
) -> Receipt | None:
    """Persist the receipt for *capsule_dir*; return it, or None with a warning.

    A repeated call returns the receipt already stored. *receipt_root* must
    already exist and must not be inside the capsule. Never raises.
    """
    try:
        return _record(attempt, capsule_dir, capsule_root, receipt_root)
    except Exception as exc:  # noqa: BLE001 — evidence must not fail the task
        # The type only: the message can hold paths or scheduler strings.
        log.warning("correlation receipt not written: %s", type(exc).__name__)
        return None


def _record(
    attempt: Attempt, capsule_dir: str, capsule_root: str, receipt_root: str
) -> Receipt:
    if not _valid_attempt(attempt):
        raise ValueError("task identity is empty, too long or of the wrong type")
    capsule = Path(capsule_dir).resolve(strict=True)
    relative = capsule.relative_to(Path(capsule_root).resolve(strict=True))
    if not receipt_root or not Path(receipt_root).is_dir():
        raise NotADirectoryError("the receipt root is not a directory")
    store = Path(receipt_root).resolve()
    if store.is_relative_to(capsule):
        raise ValueError("the receipt root is inside the capsule")
    if not _RUN_ID_RE.fullmatch(capsule.name):
        raise ValueError("the capsule directory name is not a run id")

    digest = capsule_digest(capsule)
    receipt = Receipt(
        schema_version=SCHEMA_VERSION if attempt.loop is None else _LOOP_VERSION,
        receipt_id=_receipt_id(attempt, capsule.name, digest),
        **{**asdict(attempt), "loop": attempt.loop},
        capsule_run_id=capsule.name,
        capsule_path=relative.as_posix(),
        capsule_digest=digest,
        identity_trust=SELF_REPORTED,
        digest_trust=SELF_REPORTED,
        recorded_at=datetime.now(timezone.utc).isoformat(),
    )
    directory = store / attempt.directory_name()
    directory.mkdir(exist_ok=True)
    final = directory / f"{receipt.receipt_id}.json"
    partial = directory / f".{uuid.uuid4().hex}.tmp"
    try:
        partial.write_text(json.dumps(_fields(receipt), sort_keys=True), encoding="utf-8")
        try:
            # Appears complete or not at all, and never replaces an earlier one.
            os.link(partial, final)
        except FileExistsError:
            stored = _read(final)
            if stored is None:
                raise ValueError("an unreadable receipt is in the way") from None
            return stored
    finally:
        partial.unlink(missing_ok=True)
    return receipt


def _fields(receipt: Receipt) -> dict[str, object]:
    """What is stored: an unknown deployment or loop is left out."""
    return without_unknown(asdict(receipt))


def _read(path: Path) -> Receipt | None:
    """The receipt at *path*, or None unless it is exactly what :func:`record` writes."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as handle:
            raw = handle.read(_MAX_RECEIPT_BYTES + 1)
        if len(raw) > _MAX_RECEIPT_BYTES:
            return None
        fields = json.loads(raw)
        loop = Loop(**fields.pop("loop")) if "loop" in fields else None
        receipt = Receipt(**fields, loop=loop)
        well_formed = (
            all(
                isinstance(value, int if key in ("map_index", "try_number") else str)
                for key, value in fields.items()
            )
            and (
                receipt.schema_version == (SCHEMA_VERSION if loop is None else _LOOP_VERSION)
                or (receipt.schema_version == _FIRST_VERSION
                    and "deployment" not in fields and loop is None)
            )
            and receipt.identity_trust == receipt.digest_trust == SELF_REPORTED
            and _valid_attempt(receipt.attempt)
            and _RUN_ID_RE.fullmatch(receipt.capsule_run_id)
            and _DIGEST_RE.fullmatch(receipt.capsule_digest)
            # The id covers neither of these two, so an edit of them shows only here.
            and len(receipt.capsule_path) <= _MAX_PATH_CHARS
            and len(receipt.recorded_at) <= _MAX_TIME_CHARS
            and datetime.fromisoformat(receipt.recorded_at)
            and receipt.receipt_id == _receipt_id(
                receipt.attempt, receipt.capsule_run_id, receipt.capsule_digest
            )
            and path.name == f"{receipt.receipt_id}.json"
            and path.parent.name == receipt.attempt.directory_name()
        )
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None  # AttributeError: the file holds a list or a scalar
    return receipt if well_formed else None


def _receipt_files(receipt_root: str) -> Iterator[Path]:
    """Every ``.json`` entry of every directory in the store.

    ``Path.glob`` is not used: it takes a directory it may not read for an empty
    one, and the receipt it hides may be the contradicting one.
    """
    for directory in sorted(Path(receipt_root).iterdir()):
        try:
            entries = sorted(directory.iterdir())
        except (NotADirectoryError, FileNotFoundError):
            continue  # a stray file, or a link to nothing
        yield from (path for path in entries if path.suffix == ".json")


def _same_deployment(receipt: Receipt, deployment: str | None) -> bool | None:
    """None if only one side names a deployment. Without any name nothing was asked."""
    if receipt.deployment == deployment:
        return True
    return None if receipt.deployment is None or deployment is None else False


def _check_name(deployment: str | None) -> None:
    if deployment == "":
        raise ValueError("deployment is empty; pass None if it is not known")


def load(
    receipt_root: str,
    *,
    dag_id: str,
    dag_run_id: str,
    task_id: str,
    map_index: int,
    deployment: str | None = None,
) -> Loaded:
    """Every receipt of one task instance, over all its tries.

    The caller supplies the identity it expects, so a receipt of another run,
    task or map index is never returned. With *deployment*, only receipts that name
    it are in ``receipts``; without, only those that name none. The ones in between
    are in ``unknown_deployment``.

    Raises:
        ValueError: *deployment* is empty.
        OSError: *receipt_root*, or a directory in it, cannot be listed, which is
            not "no receipts".
    """
    tasks, rejected = load_tasks(
        receipt_root, dag_id=dag_id, dag_run_id=dag_run_id, deployment=deployment
    )
    return tasks.get((task_id, map_index), Loaded((), rejected, ()))


def load_tasks(
    receipt_root: str, *, dag_id: str, dag_run_id: str, deployment: str | None = None
) -> tuple[dict[tuple[str, int], Loaded], int]:
    """:func:`load` for every ``(task_id, map_index)`` of one DAG run that has a receipt.

    Reads the store once. The number is that of the rejected files in the store.

    Raises:
        ValueError: *deployment* is empty.
        OSError: as for :func:`load`.
    """
    _check_name(deployment)
    found: defaultdict[tuple[str, int], list[Receipt]] = defaultdict(list)
    unknown: defaultdict[tuple[str, int], list[Receipt]] = defaultdict(list)
    claims: Counter[str] = Counter()
    rejected = 0
    for path in _receipt_files(receipt_root):
        receipt = _read(path)
        if receipt is None:
            rejected += 1
            continue
        claims[receipt.capsule_run_id] += 1
        if (receipt.dag_id, receipt.dag_run_id) != (dag_id, dag_run_id):
            continue
        same = _same_deployment(receipt, deployment)
        if same is not False:
            group = found if same else unknown
            group[receipt.task_id, receipt.map_index].append(receipt)
    return {
        key: _loaded(found.get(key, []), unknown.get(key, []), claims, rejected)
        for key in sorted({*found, *unknown})
    }, rejected


#: Where in its task instance an attempt ran: the loop position, if any, and the try.
Position = tuple[Loop | None, int]


def position(receipt: Receipt) -> Position:
    return receipt.loop, receipt.try_number


def position_order(where: Position) -> tuple[int, int, str, int]:
    """By loop iteration, rerun of the loop and try; outside a loop by try alone."""
    loop, number = where
    if loop is None:
        return 0, 0, "", number
    return loop.iteration, loop.trajectory, loop.region_id, number


def conflicts(found: Iterable[Receipt]) -> set[Position]:
    """The positions of one task instance that more than one capsule may belong to.

    Two receipts at one position are two answers. A receipt with no loop position, beside
    receipts of loop iterations for the same try, may belong to any of them, so that try
    number is in conflict at every one of its positions.
    """
    per_position = Counter(position(r) for r in found)
    looped = {number for loop, number in per_position if loop is not None}
    unplaced = looped & {number for loop, number in per_position if loop is None}
    return {
        (loop, number)
        for (loop, number), count in per_position.items()
        if count > 1 or number in unplaced
    }


def _loaded(
    found: list[Receipt], unknown: list[Receipt], claims: Counter[str], rejected: int
) -> Loaded:
    for group in (found, unknown):
        group.sort(key=lambda r: (*position_order(position(r)), r.receipt_id))
    own = Counter(r.capsule_run_id for r in found)
    return Loaded(
        tuple(found),
        rejected,
        tuple(sorted({number for _, number in conflicts(found)})),
        tuple(sorted(c for c, n in own.items() if claims[c] > n)),
        tuple(unknown),
    )


def load_run(
    receipt_root: str, *, dag_id: str, dag_run_id: str, deployment: str | None = None
) -> tuple[tuple[Receipt, ...], int]:
    """Every receipt of one DAG run, and the number of rejected files in the store.

    *deployment* works as in :func:`load`, but receipts of an unknown one are only
    left out here, not reported.

    Raises:
        ValueError: *deployment* is empty.
        OSError: the store, or a directory in it, cannot be listed.
    """
    found, _, rejected = scan_run(
        receipt_root, dag_id=dag_id, dag_run_id=dag_run_id, deployment=deployment
    )
    return found, len(rejected)


def scan_run(
    receipt_root: str, *, dag_id: str, dag_run_id: str, deployment: str | None
) -> tuple[tuple[Receipt, ...], tuple[Receipt, ...], tuple[str, ...]]:
    """As :func:`load_run`, with the receipts of an unknown deployment in the middle and
    the rejected files as ``directory/file`` in the store."""
    _check_name(deployment)
    found: list[Receipt] = []
    unknown: list[Receipt] = []
    rejected: list[str] = []
    for path in _receipt_files(receipt_root):
        receipt = _read(path)
        if receipt is None:
            rejected.append(f"{path.parent.name}/{path.name}")
        elif (receipt.dag_id, receipt.dag_run_id) == (dag_id, dag_run_id):
            same = _same_deployment(receipt, deployment)
            if same is not False:
                (found if same else unknown).append(receipt)
    return tuple(found), tuple(unknown), tuple(rejected)


def _capsule_of(receipt: Receipt, capsule_root: str) -> Path | None:
    """The receipt's capsule, or None if it is not below *capsule_root*.

    A receipt is unsigned, so its path can be absolute, climb out with ``..`` or go
    through a link.

    Raises:
        OSError, ValueError, RuntimeError: the path cannot be resolved. RuntimeError is
            a loop of links, on Python 3.12.
    """
    root = Path(capsule_root).resolve(strict=True)
    capsule = (root / receipt.capsule_path).resolve(strict=True)
    if not capsule.is_relative_to(root) or capsule.name != receipt.capsule_run_id:
        return None
    return capsule


def check_receipt(receipt: Receipt, capsule_root: str) -> str:
    """``verified``, ``mismatch`` or ``unavailable``: the digest against the disk.

    Not a signature or seal check; see ``nova verify`` for that.
    """
    try:
        capsule = _capsule_of(receipt, capsule_root)
        if capsule is None:
            return UNAVAILABLE
        actual = capsule_digest(capsule)
    except (OSError, ValueError, RuntimeError):
        return UNAVAILABLE
    return VERIFIED if actual == receipt.capsule_digest else MISMATCH


def _started(receipt: Receipt, capsule_root: str) -> datetime | None:
    """When the capsule says its run started, or None if that cannot be read."""
    try:
        capsule = _capsule_of(receipt, capsule_root)
        if capsule is None:
            return None
        # Whoever can write the capsule root chose this file: a FIFO must not block.
        descriptor = os.open(
            capsule / "capsule.yaml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            raw = handle.read(_MAX_MANIFEST_BYTES + 1)
        if len(raw) > _MAX_MANIFEST_BYTES:
            return None
        ((_, value),) = _STARTED_RE.findall(raw.decode("utf-8"))
        started = datetime.fromisoformat(value)
    except (OSError, ValueError, RuntimeError):
        return None
    return started if started.tzinfo is not None else None


def tries_in_order(found: Iterable[Receipt], capsule_root: str) -> bool:
    """Whether each later try of one task instance has a capsule that started later.

    A capsule does not name its try, and a receipt is unsigned, so capsules that were
    exchanged between tries still verify. Their start times are under the seal, and
    Airflow starts a try only after the one before. False also when a start cannot be
    read, when a capsule is not below *capsule_root*, and when the clocks of two workers
    disagree by more than the time between the tries: it is a reason to look, not a
    proof. Check seals and digests separately.

    One try alone is always in order: a capsule of another task is not noticed here.
    """
    return _in_order(sorted(found, key=lambda r: r.try_number), capsule_root)


def iterations_in_order(found: Iterable[Receipt], capsule_root: str) -> bool:
    """:func:`tries_in_order` over all tries of all loop iterations of one task.

    Airflow runs iterations one after another, so every try of an iteration comes before
    the first of the next. False also if one early iteration was run again by itself after
    a later one: that cannot be told from exchanged capsules.
    """
    looped = [(r.loop.iteration, r.try_number, r) for r in found if r.loop]
    return _in_order([r for _, _, r in sorted(looped, key=lambda x: x[:2])], capsule_root)


def _in_order(ordered: list[Receipt], capsule_root: str) -> bool:
    if len(ordered) < 2:
        return True
    starts = [_started(r, capsule_root) for r in ordered]
    return all(
        a is not None and b is not None and a < b
        for a, b in zip(starts, starts[1:], strict=False)
    )
