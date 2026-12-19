"""Scores of a sealed capsule, kept outside it (experimental).

A seal covers a capsule's files, so nothing scored afterwards goes into the capsule: it
goes to ``$NOVAFABRIC_HOME/scores/<run_id>/<seal id>.jsonl``, one ``Score`` per line, as in
``scores.jsonl``. The seal id is the SHA-256 of the signed payload (ADR-0251 §2), so a record
belongs to those sealed bytes and not to another capsule with the same run id. An unsealed
capsule keeps its own ``scores.jsonl``.

Readers use :func:`capsule_scores` (or :func:`scores_at` for a path a caller typed), writers
:func:`append_capsule_score`. The signature of a seal is not checked here; ``nova verify``
does that.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._capsule_manifest import SEALED_ENVELOPE, CapsuleManifestError, signed_payload
from novafabric._paths import nova_home
from novafabric._safe_path import is_safe_path_segment
from novafabric.capsule._manifest_write import is_sealed
from novafabric.capsule._unseal import kept_seal_names
from novafabric.eval.scores import SCORES_FILENAME, Score, append_score, read_scores

SCORE_STORE_DIRNAME = "scores"
_MAX_ENVELOPE_BYTES = 64 * 1024 * 1024

logger = logging.getLogger(__name__)


class ScoreStoreError(ValueError):
    """The store cannot say where this capsule's scores belong; nothing is written."""


def score_store_dir(data_dir: Path | None = None) -> Path:
    """The one place the store's location is decided: ``<data_dir or NOVAFABRIC_HOME>/scores``."""
    return (nova_home() if data_dir is None else Path(data_dir)) / SCORE_STORE_DIRNAME


def _log_for(capsule_dir: Path, envelope: str, data_dir: Path | None) -> Path | None:
    """The store file for one envelope of *capsule_dir*, or None when it cannot be named."""
    from novafabric.trust.novaseal.capsule_verify import derive_capsule_id  # noqa: PLC0415

    try:
        data = read_capsule_file(
            capsule_dir, envelope, operation="the score store", max_bytes=_MAX_ENVELOPE_BYTES
        )
        run_id = signed_payload(data).get("run_id")
    except (OSError, CapsuleEntryError, CapsuleManifestError) as exc:
        logger.warning("no score store for %s: %s cannot be read: %s", capsule_dir, envelope, exc)
        return None
    seal_id = derive_capsule_id(data)
    if not isinstance(run_id, str) or not is_safe_path_segment(run_id) or not seal_id:
        logger.warning("no score store for %s: %s names no usable run", capsule_dir, envelope)
        return None
    return score_store_dir(data_dir) / run_id / f"{seal_id}.jsonl"


def stored_score_logs(capsule_dir: str | Path, data_dir: Path | None = None) -> list[Path]:
    """The store files that hold scores of *capsule_dir*, whether or not they exist yet.

    One for the seal it carries and one for each seal that was renamed away (``nova
    redact``), so removing a seal does not hide what was scored under it.
    """
    capsule_dir = Path(capsule_dir)
    envelopes = [SEALED_ENVELOPE] if is_sealed(capsule_dir) else []
    envelopes += [f"{name}/manifest.dsse" for name in kept_seal_names(capsule_dir)]
    logs = [_log_for(capsule_dir, envelope, data_dir) for envelope in envelopes]
    return list(dict.fromkeys(log for log in logs if log is not None))


def capsule_scores(capsule_dir: str | Path, data_dir: Path | None = None) -> list[Score]:
    """Every score of a capsule: its own ``scores.jsonl``, then the store.

    Raises:
        ValueError: a log is linked, special or holds an unreadable record.
    """
    capsule_dir = Path(capsule_dir)
    scores = read_scores(capsule_dir / SCORES_FILENAME, capsule_member=True)
    for log in stored_score_logs(capsule_dir, data_dir):
        scores.extend(read_scores(log, capsule_member=True))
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


def score_log_for_write(capsule_dir: str | Path, data_dir: Path | None = None) -> Path:
    """Where the next score of a capsule is written.

    Raises:
        ScoreStoreError: the capsule is sealed and its seal cannot be read.
    """
    capsule_dir = Path(capsule_dir)
    if not is_sealed(capsule_dir):
        return capsule_dir / SCORES_FILENAME
    log = _log_for(capsule_dir, SEALED_ENVELOPE, data_dir)
    if log is None:
        raise ScoreStoreError(
            f"capsule {capsule_dir.name} is sealed and its seal cannot be read, so its "
            "scores have no place to go. Nothing was written."
        )
    if os.path.islink(log.parent):
        raise ScoreStoreError(f"{log.parent} is a link. Nothing was written.")
    return log


def append_capsule_score(
    capsule_dir: str | Path, score: Score, data_dir: Path | None = None
) -> Path:
    """Append *score* where :func:`score_log_for_write` says, and return that path.

    Raises:
        ScoreStoreError: the capsule is sealed and its seal cannot be read.
    """
    log = score_log_for_write(capsule_dir, data_dir)
    append_score(log, score)
    return log
