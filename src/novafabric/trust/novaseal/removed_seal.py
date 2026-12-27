"""A seal removed without a record reads as tampering when the log says the run was sealed.

The log is append-only and holds an entry per seal, with the run's ``run_id`` and its
sorted evidence digests. A capsule whose ``.seal/`` is gone, with no
unseal record explaining the removal, but whose ``run_id`` is in that log, was sealed
and is no longer. That is tampering, not "never sealed".

The match is on ``run_id``. The digest set only words the finding: matching on it as a
condition would let whoever removes the seal also rewrite ``capsule.yaml``'s digests
and clear the finding. Matching a single digest is wrong too: identical or empty files
are shared across runs.

For the same reason a ``capsule.yaml`` that cannot be parsed is a finding where the log
names runs: nothing then tells which run the capsule was, so a removed seal cannot be
ruled out.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast

import yaml

from novafabric._bounded_yaml import safe_load
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._oneline import visible
from novafabric.trust.novaseal.log_location import normalize_location
from novafabric.trust.novaseal.merkle import MerkleError, MerkleLog, MerkleTrees, RunIndex

_Answer = TypeVar("_Answer")

_OPERATION = "removed seal check"

#: What parsing a document raises. PyYAML lets the last three out of its tag
#: constructors (``!!bool x``, ``!!int ''``, ``!!timestamp x``).
_PARSE_ERRORS = (yaml.YAMLError, ValueError, KeyError, IndexError, AttributeError)


class _UnparsableManifest(Exception):
    """``capsule.yaml`` was read and is not a YAML mapping."""


#: The finding when the manifest cannot say which run this is: a failure, but no claim
#: that a seal was removed. A message worded from ``seal_removed`` alone must check it.
CANNOT_TELL_SEALED = (
    "capsule.yaml cannot be parsed, so it cannot be told whether this run was "
    "sealed: the NovaSeal log holds seals, .seal/ is not here and no unseal record "
    "explains it. This capsule is damaged or tampered with, not merely unsealed."
)


#: Said when the configured log is in Postgres, which this check does not read.
LOG_NOT_CHECKED = (
    "the NovaSeal log configured here is in Postgres and was not checked for this run, "
    "so it cannot be ruled out that a seal was removed from this capsule"
)

#: Said when there is a configured log and it, or an entry of it, could not be read. It names
#: no path: the answers of ``nova serve`` carry it too.
LOG_NOT_READ = (
    "the NovaSeal log configured here could not be read, or not all of it, so it cannot "
    "be ruled out that a seal was removed from this capsule"
)


#: Said when the configuration that names the log cannot be used. No path, as above.
CONFIG_NOT_USABLE = (
    "the NovaSeal configuration here cannot be used, so the log it names was not checked for "
    "this run and it cannot be ruled out that a seal was removed from this capsule"
)


#: Said when the log names runs and the capsule does not say which one it is.
RUN_NOT_NAMED = (
    "capsule.yaml is missing or names no run, so the NovaSeal log could not be searched for "
    "this capsule, and it cannot be ruled out that a seal was removed from it"
)


class RunLog(Protocol):
    """The part of a Merkle log this check reads. A log with an entry that cannot be read
    raises instead of answering that it does not hold the run."""

    def run_entries(self, run_id: str) -> list[dict[str, Any]]: ...

    def names_a_run(self) -> bool: ...


class _LogInPostgres(MerkleError):
    """A configured log is in Postgres, which this check does not read."""


class ConfiguredLog:
    """This host's logs as one: the one it seals into, and its ``previous_merkle_dbs``.

    A capsule sealed before the host moved to a new log verifies against the old one, so a
    seal removed from it is looked for there too. A log that cannot be read stops no other
    from answering; where none of them does, the question raises what stopped it.

    Each log is read once for all the capsules of one answer. Make one per answer and drop
    it: a seal appended later is not seen. A read that fails is not kept, so the next
    capsule tries again, as it would on its own. With *keep* false nothing is kept, for one
    capsule of a large log.
    A Postgres log is not opened here: reading it raises, as for a log that is damaged.
    """

    def __init__(self, *, keep: bool = True) -> None:
        self._keep = keep
        self._indexes: dict[str, RunIndex] = {}
        self._places: list[str] | None = None
        #: Of the same logs, for the capsules that do have a seal.
        self.trees = MerkleTrees()

    def run_entries(self, run_id: str) -> list[dict[str, Any]]:
        """As :meth:`RunLog.run_entries`."""
        answers = self._ask(lambda log: log.run_entries(run_id))
        return [entry for entries in answers for entry in entries]

    def has_a_log(self) -> bool:
        """False when nothing is at any configured log's place. Opens nothing.

        ``True`` for whatever cannot be ruled out: a log in Postgres, a place that cannot
        be looked at or named, previous logs that are not known.

        Raises:
            SealConfigError: the current log's place cannot be told.
        """
        places, failure = self._known_places()
        if failure is not None:
            return True
        for place in places:
            try:
                location = normalize_location(place)
                if isinstance(location, str):
                    return True
                os.stat(location)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (MerkleError, OSError, ValueError):
                return True
            return True
        return False

    def names_a_run(self) -> bool:
        """False when there is no log, or none names a run: no manifest need be read."""
        return bool(self._ask(lambda log: log.names_a_run()))

    def _ask(self, question: Callable[[RunLog], _Answer]) -> list[_Answer]:
        """What the logs answer, without the empty answers.

        Raises what kept a log from being found or read when no log has an answer.
        """
        answers: list[_Answer] = []
        places, failure = self._known_places()
        for place in places:
            try:
                answer = self._ask_one(place, question)
            except (MerkleError, sqlite3.DatabaseError, OSError, ValueError) as exc:
                failure = failure or exc
            else:
                if answer:
                    answers.append(answer)
        if failure is not None and not answers:
            raise failure
        return answers

    def _known_places(self) -> tuple[list[str], Exception | None]:
        """Where the logs are, and why the previous ones are not known."""
        from novafabric.trust.novaseal.config import (  # noqa: PLC0415
            SealConfigError,
            previous_merkle_db_uris,
            resolve_merkle_db_uri,
        )

        if self._places is not None:
            return self._places, None
        current = resolve_merkle_db_uri()
        try:
            places = list(dict.fromkeys([current, *previous_merkle_db_uris()]))
        except SealConfigError as exc:
            return [current], exc
        if self._keep:
            self._places = places
        return places, None

    def _ask_one(self, place: str, question: Callable[[RunLog], _Answer]) -> _Answer:
        if (index := self._indexes.get(place)) is not None:
            return question(index)
        log = _open_log(place)
        if log is None:
            index = RunIndex({})
        else:
            try:
                if not self._keep:
                    return question(log)
                index = log.run_index()
            finally:
                log.close()
        if self._keep:
            self._indexes[place] = index
        return question(index)


def _open_log(location: str) -> MerkleLog | None:
    """The log at *location*, read-only, or None when there is none.

    Raises what opening it raises: always for a log in Postgres, and for anything at its
    place that is not a readable file.
    """
    from novafabric.trust.novaseal.merkle import open_existing_merkle_log  # noqa: PLC0415

    place = normalize_location(location)
    if isinstance(place, str):
        raise _LogInPostgres("a log in Postgres is not read here")
    log = open_existing_merkle_log(place, read_only=True)
    if log is None:
        # "Not a file" is not "no log": a directory is there, or (from Python 3.14, where
        # is_file() hides the error) this user may not look.
        try:
            os.stat(place)
        except (FileNotFoundError, NotADirectoryError):
            return None
        raise OSError("a configured NovaSeal log is not a file")
    return cast(MerkleLog, log)  # a Postgres log was refused above


def capsule_manifest(capsule_dir: Path) -> dict[str, Any] | None:
    """The capsule's ``capsule.yaml`` as a mapping, or None when there is none to read.

    Raises:
        _UnparsableManifest: the file was read and is not a YAML mapping.
    """
    try:
        raw = read_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION)
    except (OSError, ValueError, CapsuleEntryError):
        return None
    try:
        manifest = safe_load(raw)
    except _PARSE_ERRORS as exc:
        raise _UnparsableManifest from exc
    if not isinstance(manifest, dict):
        raise _UnparsableManifest
    return manifest


def removed_seal_finding(capsule_dir: Path, log: RunLog) -> str | None:
    """Why a capsule without ``.seal/`` is tampered with, or None when the log names no run.

    The caller has already established that no unseal record explains the removal.
    """
    return _search(capsule_dir, log)[0]


def _search(capsule_dir: Path, log: RunLog) -> tuple[str | None, str | None]:
    """``(finding, why nothing could be looked up)``; at most one is set."""
    from novafabric.trust.novaseal import _run_identity  # noqa: PLC0415

    try:
        manifest = capsule_manifest(capsule_dir)
    except _UnparsableManifest:
        return (CANNOT_TELL_SEALED if log.names_a_run() else None), None
    run_id = None if manifest is None else manifest.get("run_id")
    if manifest is None or not isinstance(run_id, str) or not run_id:
        return None, (RUN_NOT_NAMED if log.names_a_run() else None)
    entries = log.run_entries(run_id)
    if not entries:
        return None, None
    recorded = _run_identity(manifest).get("evidence_sha256")
    same_evidence = recorded is not None and any(
        entry.get("evidence_sha256") == recorded for entry in entries
    )
    evidence = (
        "The capsule's evidence still matches what was sealed."
        if same_evidence
        else "The capsule's evidence does not match what was sealed."
    )
    return (
        f"run {run_id} was sealed (the NovaSeal log holds its seal), but .seal/ is gone and "
        f"no unseal record explains it: this is tampering, not an unseal. {evidence}"
    ), None


def unexplained_seal_finding(capsule_dir: Path) -> str | None:
    """Why the kept seals of a capsule with no ``.seal/`` are unexplained, or None.

    A seal renamed away with no record naming it is not "never sealed": ``nova verify``
    reports it, so the exports and ``nova assure`` must too. No log is needed. A record
    that cannot be used explains nothing.
    """
    from novafabric.capsule._unseal import (  # noqa: PLC0415
        UnsealError,
        kept_seal_names,
        unseal_state,
    )

    try:
        state = unseal_state(capsule_dir)
    except UnsealError as exc:
        kept = visible(", ".join(kept_seal_names(capsule_dir)))
        return f"capsule is not sealed, {kept}/ is a kept seal, and {exc}" if kept else None
    if state is None or not state.unexplained:
        return None
    return state.unexplained_message


def _explained(capsule_dir: Path) -> bool:
    """Whether a recorded removal, or a kept seal nothing names, says what happened."""
    from novafabric.capsule._unseal import UnsealError, unseal_state  # noqa: PLC0415

    try:
        state = unseal_state(capsule_dir)
    except UnsealError:
        return False
    return state is not None and (state.event is not None or bool(state.unexplained))


def removed_seal_not_checked(
    capsule_dir: Path, shared: ConfiguredLog | None = None
) -> str | None:
    """Why :func:`removed_seal_finding_here` could not look, or None when it did.

    For a capsule with no ``.seal/`` and no finding: a caller that then says "not sealed"
    says this too. :data:`LOG_NOT_CHECKED` for a log in Postgres; :data:`LOG_NOT_READ` for
    one that cannot be read, or that has an entry that cannot be: that entry may be this
    run's; :data:`CONFIG_NOT_USABLE` when the log's place is unknown, also because a key that
    nothing reads may name one, or when a listed previous log is not there;
    :data:`RUN_NOT_NAMED` when the capsule names no run to look for. None when the capsule
    itself explains the removal, or there is no log. *shared* is the one given to
    :func:`removed_seal_finding_here`.
    """
    from novafabric.trust.novaseal.config import (  # noqa: PLC0415
        SealConfigError,
        log_place_is_a_guess,
    )

    finding, reason = _look_in_log(capsule_dir, shared)
    if finding is not None or reason is not None or _explained(capsule_dir):
        return reason
    try:
        return CONFIG_NOT_USABLE if log_place_is_a_guess() else None
    except SealConfigError:  # the file changed since the log was looked up
        return CONFIG_NOT_USABLE


def removed_seal_finding_here(
    capsule_dir: Path, shared: ConfiguredLog | None = None
) -> str | None:
    """The tampering finding against this host's configured logs, or None.

    None when a recorded removal (or a kept seal nothing names) explains the missing
    seal, when no log is configured or readable, or when the log names no run. When the log
    could not be searched (:func:`removed_seal_not_checked`) None says nothing. Read-only: it
    never creates a log. To check many capsules with one read of the log, pass them
    all the same *shared*.
    """
    return _look_in_log(capsule_dir, shared)[0]


def removed_seal_log_not_read(capsule_dir: Path, shared: ConfiguredLog | None = None) -> bool:
    """Whether :func:`removed_seal_not_checked` has a reason to give.

    For a capsule with no ``.seal/`` and no finding. Not a finding: it says only what was not
    checked.
    """
    return removed_seal_not_checked(capsule_dir, shared) is not None


def _look_in_log(
    capsule_dir: Path, shared: ConfiguredLog | None = None
) -> tuple[str | None, str | None]:
    """``(finding, why not looked)``: the second is None when there is no log to look in."""
    from novafabric.trust.novaseal.config import SealConfigError  # noqa: PLC0415

    if _explained(capsule_dir):
        return None, None
    try:
        if shared is None:
            own = ConfiguredLog(keep=False)
            # With no log there is nothing to ask, so a large manifest is not parsed for it.
            return _search(capsule_dir, own) if own.has_a_log() else (None, None)
        return _search(capsule_dir, shared) if shared.names_a_run() else (None, None)
    except SealConfigError:
        return None, CONFIG_NOT_USABLE
    except _LogInPostgres:
        return None, LOG_NOT_CHECKED
    except (MerkleError, sqlite3.DatabaseError, OSError, ValueError):
        return None, LOG_NOT_READ
