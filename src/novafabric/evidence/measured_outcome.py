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

Limit, stated: the digests come from files the signing key holder supplies. This
module does not verify either capsule's seal; ``nova verify`` does, and a caller who
forges a replay capsule is not detected here.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from novafabric._capsule_fs import read_capsule_file

METHOD = "capsule-outputs: exit_code + outputs/stdout.txt + outputs/stderr.txt, exact bytes"
_STREAMS = ("outputs/stdout.txt", "outputs/stderr.txt")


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


def _manifest(capsule_dir: Path, role: str) -> dict[str, Any]:
    try:
        raw = read_capsule_file(capsule_dir, "capsule.yaml", operation="outcome comparison")
    except FileNotFoundError as exc:
        raise UnsupportedEquivalenceError(f"the {role} capsule has no capsule.yaml") from exc
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise UnsupportedEquivalenceError(f"the {role} capsule.yaml is not valid YAML") from exc
    if not isinstance(data, dict):
        raise UnsupportedEquivalenceError(f"the {role} capsule.yaml is not a mapping")
    return data


def _stream_sha256(capsule_dir: Path, rel: str) -> str | None:
    try:
        data = read_capsule_file(capsule_dir, rel, operation="outcome comparison")
    except FileNotFoundError:
        return None
    return hashlib.sha256(data).hexdigest()


def _outcome_digest(capsule_dir: Path, manifest: dict[str, Any], role: str) -> str:
    exit_code = manifest.get("exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        raise UnsupportedEquivalenceError(
            f"the {role} capsule records no integer exit_code, so its outcome cannot be measured"
        )
    facets = {
        "exit_code": exit_code,
        "streams": {rel: _stream_sha256(capsule_dir, rel) for rel in _STREAMS},
    }
    canonical = json.dumps(facets, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _capsule_sha256(capsule_dir: Path) -> str:
    raw = read_capsule_file(capsule_dir, "capsule.yaml", operation="outcome comparison")
    return hashlib.sha256(raw).hexdigest()


def measure_comparison(original_capsule: Path, replay_capsule: Path) -> MeasuredComparison:
    """Derive the digest pair from an original capsule and its replay capsule.

    Raises:
        UnsupportedEquivalenceError: a capsule cannot be measured, the "original" is
            itself a replay, or the replay capsule does not name this original and a
            replay mode.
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
    return MeasuredComparison(
        original_outcome_digest=_outcome_digest(original_capsule, original, "original"),
        replay_outcome_digest=_outcome_digest(replay_capsule, replay, "replay"),
        executed=True,
        method=METHOD,
        original_run_id=run_id,
        replay_run_id=replay_run_id,
        original_capsule_sha256=_capsule_sha256(original_capsule),
        replay_capsule_sha256=_capsule_sha256(replay_capsule),
        replay_mode=mode,
        scope=["exit_code", *_STREAMS],
    )
