"""Measured outcome comparison, derived from two capsules (ADR-0094 B amendment).

``BIT_EXACT`` claims that a replay reproduced the original run byte for byte. A
digest string typed by a caller, or a flag saying it executed, proves neither. This
module derives the claim's evidence from the two capsules themselves:

- the **original** capsule's recorded exit code and ``outputs/stdout.txt`` /
  ``outputs/stderr.txt``;
- the **replay** capsule a re-executing replay writes (ADR-0321), which names the
  original (``replay_of_run_id``) and the mode it ran in (``replay_mode``) and holds
  the replayed streams.

Both sides are read the same way and hashed over exact bytes (no normalisation:
byte-exact means byte-exact). A capsule with no integer ``exit_code``, or a replay
capsule that does not name this original, is not a measurement and raises
:class:`UnsupportedEquivalenceError`. An output stream capture writes only when it is
not empty, so an absent stream is recorded as ``null``, the same on both sides.

Scope, stated: the digest covers the exit code, the two output streams and the recorded
model-call, tool-call and file-effect files, as bytes. A pair in which neither side has
any output stream is refused: two silent runs with the same exit code are not evidence of
anything. Anything a capsule does not record (side effects outside the recorded files,
network traffic not captured) is outside the comparison.

A capsule whose ``metadata.workload_output`` is ``incomplete`` is refused: equal parts of
two streams do not show that the streams were equal.

Seals: each capsule's seal is read (ADR-0332) and a capsule whose seal does not verify is
refused; ``BIT_EXACT`` needs both seals to verify. The seal's signer is self-asserted, so
a holder of a signing key can still seal a capsule it wrote; the seal shows that the
capsule was not changed after it was sealed, not that it was produced by an execution.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric.replay._capsule_seal import read_capsule_seal

METHOD = (
    "capsule-outputs: exit_code + output streams + recorded model-call, tool-call and "
    "file-effect files, exact bytes"
)
_STREAMS = ("outputs/stdout.txt", "outputs/stderr.txt")
_RECORDS = ("model-calls.jsonl", "tool-calls.jsonl", "file-effects.json")

#: Largest file read for a measurement (capture keeps at most 64 MiB of a stream); a larger
#: one is refused rather than truncated.
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024


class UnsupportedEquivalenceError(ValueError):
    """The evidence does not back the equivalence class asked for; nothing is signed."""


class MeasuredComparison(BaseModel):
    """The measured digest pair that backs a ``BIT_EXACT`` claim, with what it was measured on.

    ``original_*`` and ``replay_*`` name the two executions and bind the digest of the
    ``capsule.yaml`` of each (which in turn binds that capsule's evidence digests);
    ``scope`` lists what was compared and ``method`` how. The signer does not take
    any of it on trust: it re-derives the whole block from the capsules
    (``attest_replay``) and refuses one they do not produce, so ``executed`` is the
    fact that a replay capsule naming the original exists, not a caller's flag. The
    identity fields are optional so a block without them still parses; the signer
    requires them.
    """

    original_outcome_digest: str
    replay_outcome_digest: str
    executed: bool
    method: str = "re-execution"
    original_run_id: str | None = None
    replay_run_id: str | None = None
    original_capsule_sha256: str | None = None
    replay_capsule_sha256: str | None = None
    replay_mode: str | None = None
    scope: list[str] | None = None


def _read(capsule_dir: Path, rel: str, *, max_bytes: int | None = None) -> bytes:
    """Read *rel* without following a link, bounded; ``FileNotFoundError`` when absent."""
    try:
        return read_capsule_file(
            capsule_dir,
            rel,
            operation="outcome comparison",
            max_bytes=MAX_FILE_BYTES if max_bytes is None else max_bytes,
        )
    except CapsuleEntryError as exc:
        raise UnsupportedEquivalenceError(f"{rel} cannot be read for a comparison: {exc}") from exc
    except OSError as exc:
        if isinstance(exc, FileNotFoundError):
            raise
        raise UnsupportedEquivalenceError(f"{rel} cannot be read for a comparison: {exc}") from exc


def _manifest(capsule_dir: Path, role: str) -> dict[str, Any]:
    try:
        raw = _read(capsule_dir, "capsule.yaml", max_bytes=MAX_MANIFEST_BYTES)
    except FileNotFoundError as exc:
        raise UnsupportedEquivalenceError(f"the {role} capsule has no capsule.yaml") from exc
    try:
        data = _bounded_yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise UnsupportedEquivalenceError(f"the {role} capsule.yaml is not valid YAML") from exc
    if not isinstance(data, dict):
        raise UnsupportedEquivalenceError(f"the {role} capsule.yaml is not a mapping")
    return data


def _file_sha256(capsule_dir: Path, rel: str) -> str | None:
    try:
        data = _read(capsule_dir, rel)
    except FileNotFoundError:
        return None
    return hashlib.sha256(data).hexdigest()


def _facets(capsule_dir: Path, manifest: dict[str, Any], role: str) -> dict[str, Any]:
    exit_code = manifest.get("exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        raise UnsupportedEquivalenceError(
            f"the {role} capsule records no integer exit_code, so its outcome cannot be measured"
        )
    metadata = manifest.get("metadata")
    if isinstance(metadata, dict) and metadata.get("workload_output") == "incomplete":
        raise UnsupportedEquivalenceError(
            f"the {role} capsule records its output as incomplete, so its outcome "
            "cannot be measured"
        )
    return {
        "exit_code": exit_code,
        "streams": {rel: _file_sha256(capsule_dir, rel) for rel in _STREAMS},
        "records": {rel: _file_sha256(capsule_dir, rel) for rel in _RECORDS},
    }


def _digest(facets: dict[str, Any]) -> str:
    canonical = json.dumps(facets, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _require_verified_seal(capsule_dir: Path, role: str) -> None:
    seal = read_capsule_seal(capsule_dir)
    if seal.state == "invalid":
        raise UnsupportedEquivalenceError(
            f"the {role} capsule's seal does not verify (reason: {seal.reason}); "
            "a capsule that changed after sealing is not a measurement"
        )
    if seal.reason is not None:
        # A verifying seal that leaves files out (no evidence digests, or a file the seal
        # does not name): the streams compared here could have been edited after sealing.
        raise UnsupportedEquivalenceError(
            f"the {role} capsule's seal does not bind its evidence files (reason: "
            f"{seal.reason}), so the compared outputs could have changed after sealing"
        )
    if seal.state != "verified":
        raise UnsupportedEquivalenceError(
            f"the {role} capsule is not sealed, so nothing shows it was not edited after "
            "the run; a comparison needs both capsules sealed and verifying"
        )


def _capsule_sha256(capsule_dir: Path) -> str:
    raw = _read(capsule_dir, "capsule.yaml", max_bytes=MAX_MANIFEST_BYTES)
    return hashlib.sha256(raw).hexdigest()


def measure_comparison(original_capsule: Path, replay_capsule: Path) -> MeasuredComparison:
    """Derive the digest pair from an original capsule and its replay capsule.

    Raises:
        UnsupportedEquivalenceError: a capsule cannot be measured, the "original" is
            itself a replay, the replay capsule does not name this original and a
            replay mode, a seal does not verify, a file cannot be read within bounds, or
            neither side recorded an output stream.
    """
    original = _manifest(original_capsule, "original")
    replay = _manifest(replay_capsule, "replay")
    run_id = original.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise UnsupportedEquivalenceError("the original capsule has no run_id")
    if original.get("replay_of_run_id") is not None:
        raise UnsupportedEquivalenceError("the original capsule is itself a replay")
    if replay.get("replay_of_run_id") != run_id:
        raise UnsupportedEquivalenceError(
            "the replay capsule does not name this original run (replay_of_run_id)"
        )
    mode = replay.get("replay_mode")
    replay_run_id = replay.get("run_id")
    if not isinstance(mode, str):
        raise UnsupportedEquivalenceError("the replay capsule records no replay_mode")
    if not isinstance(replay_run_id, str) or not replay_run_id:
        raise UnsupportedEquivalenceError("the replay capsule has no run_id")
    if replay_run_id == run_id:
        raise UnsupportedEquivalenceError("the replay capsule is the original run itself")
    _require_verified_seal(original_capsule, "original")
    _require_verified_seal(replay_capsule, "replay")
    original_facets = _facets(original_capsule, original, "original")
    replay_facets = _facets(replay_capsule, replay, "replay")
    if all(
        digest is None
        for facets in (original_facets, replay_facets)
        for digest in facets["streams"].values()
    ):
        raise UnsupportedEquivalenceError(
            "neither capsule recorded any output stream, so equal exit codes compare nothing"
        )
    return MeasuredComparison(
        original_outcome_digest=_digest(original_facets),
        replay_outcome_digest=_digest(replay_facets),
        executed=True,
        method=METHOD,
        original_run_id=run_id,
        replay_run_id=replay_run_id,
        original_capsule_sha256=_capsule_sha256(original_capsule),
        replay_capsule_sha256=_capsule_sha256(replay_capsule),
        replay_mode=mode,
        scope=["exit_code", *_STREAMS, *_RECORDS],
    )
