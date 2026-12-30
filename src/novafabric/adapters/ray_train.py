"""Opt-in capture of Ray Train workers and their checkpoints (experimental).

One Run Capsule per **observed execution** of a training loop on one worker::

    @capture_train_worker("train")
    def train_loop(config):
        ...
        record_checkpoint(checkpoint_dir)

    TorchTrainer(train_loop, scaling_config=ScalingConfig(num_workers=2)).fit()

Ray is never imported at module import and is not a NovaFabric dependency. Rank and world size
come from ``ray.train.get_context()`` inside the worker; environment variables are not read.

The loop may also name what it used: :func:`record_dataset`, :func:`record_model`, and
:func:`record_restored_checkpoint` for the checkpoint a restarted worker resumed from, which
links the two executions. :func:`record_tune_trial` names the Ray Tune trial the run belongs to:
a training worker cannot read it, so the trial passes it in.

A digest is ``verified`` only when this process read the bytes itself, within the size and
count limits and without following a link. A digest the caller passes and we did not compute
is ``self_reported``. No checkpoint, dataset or model content is copied into the capsule.

A capture failure never fails training: the loop runs uncaptured and the failure is logged. The
refusal of ``NOVAFABRIC_CAPTURE_STRICT`` and a replay divergence are no failures and are raised.
"""
from __future__ import annotations

import contextvars
import functools
import hashlib
import importlib
import inspect
import json
import logging
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from novafabric.adapters._capsule import (
    AdapterCapture,
    UncapturedRun,
    begin_capture,
    leave,
)
from novafabric.adapters._refs import clean_ref
from novafabric.adapters._streaming import record_outcome
from novafabric.capture.hooks import ConcurrentCaptureRefused
from novafabric.replay._errors import ReplayDivergenceError

logger = logging.getLogger(__name__)

EXTENSION_KEY = "io.novafabric.ray_train"
#: Defaults for what one :func:`record_checkpoint` call will read before it gives up.
MAX_CHECKPOINT_BYTES = 1 << 30
MAX_CHECKPOINT_ENTRIES = 1000
_MAX_DEPTH = 32
#: Most entries of each kind (checkpoints, restored checkpoints, datasets, models).
_MAX_CHECKPOINTS = 100
_MAX_TEXT = 512
_CHUNK = 1 << 20
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_F = TypeVar("_F", bound=Callable[..., Any])

#: The extension facet of the captured worker running on this thread.
_CURRENT: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "novafabric_ray_train_facet", default=None
)


class _NotVerifiable(Exception):
    """Why a checkpoint could not be hashed; the message is a fixed reason code."""


@dataclass(frozen=True)
class _Spec:
    name: str
    data_dir: Path | None


def capture_train_worker(
    name: str | None = None, *, data_dir: Path | None = None
) -> Callable[[_F], _F]:
    """Decorate a ``train_loop_per_worker`` so each worker execution writes a capsule.

    Ray Train calls the loop synchronously, so coroutine and generator functions are refused.
    """

    def decorate(func: _F) -> _F:
        if (
            inspect.iscoroutinefunction(func)
            or inspect.isgeneratorfunction(func)
            or inspect.isasyncgenfunction(func)
        ):
            raise TypeError("capture_train_worker supports plain functions only")
        spec = _Spec(name or func.__qualname__, data_dir)

        # functools.wraps keeps the signature Ray inspects to decide whether to pass a config.
        # The wrapper uses only module-level functions: Ray pickles it by value, together with
        # every global it names, and a ContextVar cannot be pickled.
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            cap, token = _begin(spec)
            try:
                return func(*args, **kwargs)
            except BaseException as exc:
                _record_failure(cap, exc)
                raise
            finally:
                _end(cap, token)

        return wrapper  # type: ignore[return-value]

    return decorate


def _begin(
    spec: _Spec,
) -> tuple[AdapterCapture | UncapturedRun, contextvars.Token[dict[str, Any] | None]]:
    cap: AdapterCapture | UncapturedRun = UncapturedRun()
    facet: dict[str, Any] | None = None
    try:
        cap = begin_capture(framework="ray-train", run_name=spec.name, data_dir=spec.data_dir)
        if isinstance(cap, AdapterCapture):
            cap.tags["run_name"] = spec.name
            # A worker's command line cannot re-run the loop, so offer replay nothing to run.
            cap.invocation = None
            facet = {"worker": _worker_facts(), "checkpoints": []}
            cap.extensions[EXTENSION_KEY] = facet
    except (ConcurrentCaptureRefused, ReplayDivergenceError):
        raise  # both are refusals the user asked for, not capture failures
    except Exception as exc:  # noqa: BLE001 -- capture never fails training
        logger.warning("novafabric: Ray Train capture not started: %s", type(exc).__name__)
    return cap, _CURRENT.set(facet)


def _end(
    cap: AdapterCapture | UncapturedRun, token: contextvars.Token[dict[str, Any] | None]
) -> None:
    leave(_CURRENT, token)
    cap.finish()


def _record_failure(cap: AdapterCapture | UncapturedRun, exc: BaseException) -> None:
    try:
        record_outcome(cap, exc)
    except Exception as error:  # noqa: BLE001 -- the training exception must win
        logger.warning("novafabric: outcome not recorded: %s", type(error).__name__)


def _worker_facts() -> dict[str, Any]:
    """Rank and size from ``ray.train.get_context()``; what cannot be read is left out."""
    try:
        context = importlib.import_module("ray.train").get_context()
    except Exception as exc:  # noqa: BLE001
        logger.debug("novafabric: no Ray Train context: %s", type(exc).__name__)
        return {}
    facts: dict[str, Any] = {}
    for key in ("world_rank", "world_size", "local_rank", "node_rank", "experiment_name"):
        try:
            value = getattr(context, f"get_{key}")()
        except Exception as exc:  # noqa: BLE001
            logger.debug("novafabric: Ray Train %s unavailable: %s", key, type(exc).__name__)
            continue
        if key == "experiment_name":
            if isinstance(value, str) and value:
                facts[key] = _clean(value)
        elif type(value) is int and value >= (1 if key == "world_size" else 0):
            facts[key] = value
    return facts


def record_checkpoint(
    path: str | os.PathLike[str] | None = None,
    *,
    ref: str | None = None,
    digest: str | None = None,
    max_bytes: int = MAX_CHECKPOINT_BYTES,
    max_entries: int = MAX_CHECKPOINT_ENTRIES,
) -> dict[str, Any] | None:
    """Add one checkpoint reference to the current worker's capsule. Never raises.

    *path* is a local file or directory to hash. *ref* is where the checkpoint lives, as you
    name it; userinfo, query and fragment are removed from a URL, and one that cannot be
    parsed is left out (``ref_rejected``). *digest* is
    ``sha256:<hex>`` from elsewhere. Returns the recorded entry, or ``None`` outside a
    captured worker.
    """
    return _record(
        "checkpoints", "checkpoint", path, ref, digest, None, max_bytes, max_entries
    )


def record_restored_checkpoint(
    path: str | os.PathLike[str] | None = None,
    *,
    ref: str | None = None,
    digest: str | None = None,
    max_bytes: int = MAX_CHECKPOINT_BYTES,
    max_entries: int = MAX_CHECKPOINT_ENTRIES,
) -> dict[str, Any] | None:
    """Record the checkpoint this worker resumed from. Never raises.

    Call it with the directory of ``ray.train.get_checkpoint()``. The aggregator links this
    execution to the capsule that recorded the same digest with :func:`record_checkpoint`.
    Arguments and result are those of :func:`record_checkpoint`.
    """
    return _record(
        "restored_checkpoints", "restored checkpoint", path, ref, digest, None,
        max_bytes, max_entries,
    )


def record_dataset(
    path: str | os.PathLike[str] | None = None,
    *,
    ref: str | None = None,
    revision: str | None = None,
    digest: str | None = None,
    max_bytes: int = MAX_CHECKPOINT_BYTES,
    max_entries: int = MAX_CHECKPOINT_ENTRIES,
) -> dict[str, Any] | None:
    """Link a dataset to the current worker's capsule, without copying it. Never raises.

    *revision* is the version you name it by. The other arguments and the result are those of
    :func:`record_checkpoint`.
    """
    return _record("datasets", "dataset", path, ref, digest, revision, max_bytes, max_entries)


def record_model(
    path: str | os.PathLike[str] | None = None,
    *,
    ref: str | None = None,
    revision: str | None = None,
    digest: str | None = None,
    max_bytes: int = MAX_CHECKPOINT_BYTES,
    max_entries: int = MAX_CHECKPOINT_ENTRIES,
) -> dict[str, Any] | None:
    """Link a model, such as the one training started from. As :func:`record_dataset`."""
    return _record("models", "model", path, ref, digest, revision, max_bytes, max_entries)


def record_tune_trial(trial_id: str) -> dict[str, Any] | None:
    """Name the Ray Tune trial this worker's run belongs to. Never raises.

    A Train worker cannot ask Ray Tune for it (``get_trial_id()`` gives ``None`` there in Ray
    2.61). Read it in the Tune trial with ``ray.tune.get_context().get_trial_id()`` and pass it
    to the loop, for example in ``train_loop_config``. It is recorded as ``self_reported``.
    Returns what was recorded, or ``None`` outside a captured worker.
    """
    try:
        facet = _CURRENT.get()
        if facet is None:
            return None
        entry: dict[str, Any] = {}
        if not isinstance(trial_id, str):
            entry["trial_id_rejected"] = "not text"
        elif not trial_id:
            entry["trial_id_rejected"] = "empty"
        else:
            try:
                entry = {"trial_id": _clean(clean_ref(trial_id)), "source": "self_reported"}
            except ValueError:
                entry["trial_id_rejected"] = "not a parsable URL"
        facet["tune_trial"] = entry
        return dict(entry)
    except Exception as exc:  # noqa: BLE001 -- capture never fails training
        logger.warning("novafabric: Tune trial not recorded: %s", type(exc).__name__)
        return None


def _record(
    key: str,
    what: str,
    path: str | os.PathLike[str] | None,
    ref: str | None,
    digest: str | None,
    revision: str | None,
    max_bytes: int,
    max_entries: int,
) -> dict[str, Any] | None:
    try:
        facet = _CURRENT.get()
        if facet is None:
            return None
        entries: list[dict[str, Any]] = facet.get(key, [])
        if len(entries) >= _MAX_CHECKPOINTS:
            facet[f"{key}_dropped"] = facet.get(f"{key}_dropped", 0) + 1
            return None
        entry = _checkpoint_entry(path, ref, digest, max_bytes, max_entries)
        if isinstance(revision, str):
            try:
                entry["revision"] = _clean(clean_ref(revision))
            except ValueError:
                entry["revision_rejected"] = "not a parsable URL"
        elif revision is not None:
            entry["revision_rejected"] = "not text"
        # Order is kept nowhere else: a restore of what this execution had already saved is
        # a reload, one before it came from another execution.
        if key == "restored_checkpoints" and entry.get("digest") in {
            saved.get("digest") for saved in facet.get("checkpoints", []) if saved.get("digest")
        }:
            entry["saved_here"] = True
        entries.append(entry)
        facet[key] = entries
        return dict(entry)
    except Exception as exc:  # noqa: BLE001 -- capture never fails training
        logger.warning("novafabric: %s not recorded: %s", what, type(exc).__name__)
        return None


def _checkpoint_entry(
    path: str | os.PathLike[str] | None,
    ref: str | None,
    digest: str | None,
    max_bytes: int,
    max_entries: int,
) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    if ref is not None and not isinstance(ref, str):
        entry["ref_rejected"] = "not text"
    elif ref is not None:
        try:
            entry["ref"] = _clean(clean_ref(ref))
        except ValueError:  # e.g. an unclosed IPv6 bracket; the digest is still recorded
            entry["ref_rejected"] = "not a parsable URL"
    claimed = digest if isinstance(digest, str) and _DIGEST.fullmatch(digest) else None
    if digest is not None and claimed is None:
        entry["self_reported_digest_rejected"] = "not sha256:<64 hex>"
    if path is not None:
        try:
            target = Path(path)
            entry["name"] = _clean(target.name)
            computed, files, size = _hash_checkpoint(target, max_bytes, max_entries)
        except _NotVerifiable as exc:
            entry["not_verified_reason"] = str(exc)
        except OSError:
            entry["not_verified_reason"] = "unreadable"
        except (TypeError, ValueError):
            entry["not_verified_reason"] = "not_a_path"
        else:
            entry.update(digest=computed, digest_source="verified", files=files, bytes=size)
            if claimed is not None and claimed != computed:
                entry["self_reported_digest"] = claimed
            return entry
    if claimed is not None:
        entry.update(digest=claimed, digest_source="self_reported")
    return entry


def _hash_checkpoint(path: Path, max_bytes: int, max_entries: int) -> tuple[str, int, int]:
    """``(digest, file count, byte count)`` of a file or directory tree.

    A file's digest is the SHA-256 of its bytes. A directory's is the SHA-256 of
    ``novafabric-tree-v1`` followed by one ``[relative path, size, sha256]`` JSON line per
    file, sorted by path. Anything that is a link or not a regular file or directory
    refuses the whole tree: a digest over part of a checkpoint would mislead.
    """
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None or os.scandir not in os.supports_fd:
        raise _NotVerifiable("unsupported_platform")
    # O_NONBLOCK: opening a FIFO must not stall training.
    flags = os.O_RDONLY | nofollow | os.O_NONBLOCK | os.O_CLOEXEC
    files: list[tuple[str, int, str]] = []
    seen = total = 0

    def hash_file(fd: int, before: os.stat_result) -> tuple[int, str]:
        nonlocal total
        sha = hashlib.sha256()
        size = 0
        while chunk := os.read(fd, _CHUNK):
            size += len(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise _NotVerifiable("too_large")
            sha.update(chunk)
        after = os.fstat(fd)
        if (size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns
        ):
            raise _NotVerifiable("changed_while_reading")
        return size, sha.hexdigest()

    def walk(fd: int, prefix: str, depth: int) -> None:
        nonlocal seen
        if depth > _MAX_DEPTH:
            raise _NotVerifiable("too_deep")
        names: list[str] = []
        with os.scandir(fd) as listing:
            for item in listing:
                seen += 1
                if seen > max_entries:
                    raise _NotVerifiable("too_many_entries")
                names.append(item.name)
        for child_name in sorted(names):
            if stat.S_ISLNK(os.stat(child_name, dir_fd=fd, follow_symlinks=False).st_mode):
                raise _NotVerifiable("link")
            child = os.open(child_name, flags, dir_fd=fd)
            try:
                info = os.fstat(child)
                relative = prefix + child_name
                if stat.S_ISDIR(info.st_mode):
                    walk(child, relative + "/", depth + 1)
                elif stat.S_ISREG(info.st_mode):
                    size, hexdigest = hash_file(child, info)
                    files.append((relative, size, hexdigest))
                else:
                    raise _NotVerifiable("special_file")
            finally:
                os.close(child)

    if stat.S_ISLNK(os.lstat(path).st_mode):
        raise _NotVerifiable("link")
    root = os.open(path, flags)
    try:
        info = os.fstat(root)
        if stat.S_ISREG(info.st_mode):
            size, hexdigest = hash_file(root, info)
            return f"sha256:{hexdigest}", 1, size
        if not stat.S_ISDIR(info.st_mode):
            raise _NotVerifiable("special_file")
        walk(root, "", 0)
    finally:
        os.close(root)
    if not files:
        raise _NotVerifiable("empty")
    tree = hashlib.sha256(b"novafabric-tree-v1\n")
    for row in sorted(files):
        tree.update(json.dumps(row).encode("ascii") + b"\n")
    return f"sha256:{tree.hexdigest()}", len(files), total


def _clean(text: str) -> str:
    """Bounded and encodable: a file name need not be valid UTF-8."""
    return text[:_MAX_TEXT].encode("utf-8", "replace").decode("utf-8")
