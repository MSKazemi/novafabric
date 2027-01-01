"""When a re-performance record carries the comparison its match verdict rests on.

One predicate, shared by everything that signs a ``match`` of ``exact`` or
``semantic-match`` and everything that counts one as support: the signer refuses a record
that fails it, and the safety-case compiler reads a record that fails it as unknown.

Only a ``mocked`` replay compares outputs with the recording (its ``fidelity`` block,
ADR-0321), so the record must say ``mocked`` and carry a ``faithful`` verdict together with
the checks it rests on: every check the replay requires for that verdict
(``REQUIRED_CHECKS`` of ``replay/_fidelity.py``, imported so the two cannot drift) is present
and equal, as is every check it requires when it reports it (``REQUIRED_WHEN_PRESENT``), the
exit code and the normalised standard output having been compared with a value
on both sides. A required check that could not be computed (``equal`` is ``None``) counts only
where the replay itself leaves such a check out of the verdict
(``UNCHECKED_WHEN_UNRECORDED``, where that exists). No other check may be unequal, except the
checks the replay reports without deciding the verdict (``ADVISORY_CHECKS``). ``exact`` never
qualifies: exact mode re-executes nothing.

The check list is an assertion by the signing process, read as recorded: nothing here
re-derives it from the capsules, so a caller that signs a hand-written block is vouching for
it with its own key. It is evidence of what the signer says its replay compared, not a
measurement a verifier can repeat.
Both shapes a check can have are read: the row ``[name, equal, recorded, replayed]`` the
signed record stores and the mapping a replay result carries.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from novafabric.capture.finalize import evidence_digests
from novafabric.evidence.measured_outcome import (
    MAX_MANIFEST_BYTES,
    UnsupportedEquivalenceError,
    _manifest,
    _read,
)
from novafabric.replay import _fidelity
from novafabric.replay._capsule_seal import read_capsule_seal
from novafabric.replay._fidelity import (
    ADVISORY_CHECKS,
    REQUIRED_CHECKS,
    REQUIRED_WHEN_PRESENT,
    VERDICT_FAITHFUL,
)

#: Checks that must have compared a value on both sides and found them equal.
MUST_AGREE: tuple[str, ...] = ("exit_code", "stdout_normalized_sha256")

#: Required checks the replay may leave uncomputed without making the verdict ``not_compared``
#: (a name that exists only in some versions of the replay module).
_MAY_BE_UNCOMPUTED: frozenset[str] = getattr(_fidelity, "UNCHECKED_WHEN_UNRECORDED", frozenset())

#: Most checks a recorded comparison may list (a longer list is refused, not truncated).
MAX_CHECKS = 64

#: Longest JSON text kept for one recorded or replayed value; a longer value is stored as
#: its digest so a signed record stays small.
MAX_VALUE_CHARS = 512


def _row(check: Any) -> tuple[str, Any, Any, Any] | None:
    if isinstance(check, dict):
        name = check.get("name")
        if isinstance(name, str):
            return name, check.get("equal"), check.get("recorded"), check.get("replayed")
    elif isinstance(check, (list, tuple)) and len(check) == 4 and isinstance(check[0], str):
        return check[0], check[1], check[2], check[3]
    return None


def _rows(fidelity: Any) -> list[tuple[str, Any, Any, Any]] | None:
    """The checks of a fidelity block as ``(name, equal, recorded, replayed)``, or ``None``."""
    if not isinstance(fidelity, dict):
        return None
    checks = fidelity.get("checks")
    if not isinstance(checks, list) or not checks or len(checks) > MAX_CHECKS:
        return None
    rows = [_row(c) for c in checks]
    return None if any(r is None for r in rows) else [r for r in rows if r is not None]


def covered_scope(fidelity: Any) -> list[str] | None:
    """The checks a faithful verdict rests on: every non-advisory check that compared and agreed."""
    rows = _rows(fidelity)
    if rows is None:
        return None
    return sorted(n for n, equal, _, _ in rows if n not in ADVISORY_CHECKS and equal is True)


def _checks_agree(fidelity: Any) -> bool:
    rows = _rows(fidelity)
    if rows is None or fidelity.get("verdict") != VERDICT_FAITHFUL:
        return False
    seen: dict[str, tuple[Any, Any, Any]] = {}
    for name, equal, recorded, replayed in rows:
        if name in ADVISORY_CHECKS:
            continue
        if equal is False:
            return False
        if name in REQUIRED_WHEN_PRESENT and equal is not True:
            return False
        seen[name] = (equal, recorded, replayed)
    for name in REQUIRED_CHECKS:
        if name not in seen:
            return False
        if seen[name][0] is not True and not (seen[name][0] is None and name in _MAY_BE_UNCOMPUTED):
            return False
    return all(seen[name][1] is not None and seen[name][2] is not None for name in MUST_AGREE)


def fidelity_contradicts(fidelity: Any, run_id: Any = None, capsule_hash: Any = None) -> str | None:
    """Why a recorded comparison contradicts a claim of equivalence, or ``None``.

    A ``diverged`` verdict, a non-advisory check that found a difference, or a binding that
    names another run or another capsule state is evidence against the claim, not merely
    too little evidence for it. A block that is only incomplete (no checks, an unfinished
    comparison, no binding) is not a contradiction.
    """
    if not isinstance(fidelity, dict):
        return None
    if fidelity.get("verdict") == "diverged":
        return "the recorded comparison diverged"
    for name, equal, _, _ in _rows(fidelity) or []:
        if name not in ADVISORY_CHECKS and equal is False:
            return f"the recorded comparison found a difference in {name}"
    binding = fidelity.get("binding")
    if isinstance(binding, dict):
        if run_id is not None and binding.get("original_run_id") not in (None, run_id):
            return "the recorded comparison is bound to another run"
        sha = binding.get("original_capsule_sha256")
        if isinstance(capsule_hash, str) and isinstance(sha, str) and sha:
            if sha != capsule_hash.removeprefix("sha256:"):
                return "the recorded comparison is bound to another capsule state"
    return None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def binding_backs_comparison(fidelity: Any, run_id: Any, capsule_hash: Any) -> bool:
    """True when the block's binding names this run and its capsule, and its scope is what the
    rows show.

    The binding carries the original and replay run ids, the SHA-256 of each ``capsule.yaml``,
    the replay mode and the scope (the checks the verdict covers). ``run_id`` and
    ``capsule_hash`` are the ones the record itself attests; a binding to other capsules does
    not back it.
    """
    binding = fidelity.get("binding") if isinstance(fidelity, dict) else None
    if not isinstance(binding, dict):
        return False
    original_run = _text(binding.get("original_run_id"))
    replay_run = _text(binding.get("replay_run_id"))
    original_sha = _text(binding.get("original_capsule_sha256"))
    replay_sha = _text(binding.get("replay_capsule_sha256"))
    if None in (original_run, replay_run, original_sha, replay_sha):
        return False
    if original_run == replay_run or binding.get("replay_mode") != "mocked":
        return False
    if original_run != run_id:
        return False
    if not isinstance(capsule_hash, str) or original_sha != capsule_hash.removeprefix("sha256:"):
        return False
    return binding.get("scope") == covered_scope(fidelity)


def fidelity_backs_match(fidelity: Any, *, run_id: Any = None, capsule_hash: Any = None) -> bool:
    """True when *fidelity* is a faithful, complete, bound comparison of this run."""
    return _checks_agree(fidelity) and binding_backs_comparison(fidelity, run_id, capsule_hash)


def comparison_backs_match(predicate: dict[str, Any]) -> bool:
    """True when a re-performance predicate carries the comparison its ``match`` rests on."""
    return (
        predicate.get("match") == "semantic-match"
        and predicate.get("replay_mode") == "mocked"
        and fidelity_backs_match(
            predicate.get("fidelity"),
            run_id=predicate.get("run_id"),
            capsule_hash=predicate.get("capsule_hash"),
        )
    )


# --- deriving and re-deriving the binding from the capsules ----------------------------


def _capsule_identity(capsule: Path, role: str) -> tuple[dict[str, Any], str]:
    """``(manifest, sha256 of capsule.yaml)`` of *capsule*; raises UnsupportedEquivalenceError."""
    raw = _read(capsule, "capsule.yaml", max_bytes=MAX_MANIFEST_BYTES)
    manifest = _manifest(capsule, role)
    return manifest, hashlib.sha256(raw).hexdigest()


def _evidence_problems(replay_capsule: Path, manifest: dict[str, Any]) -> list[str]:
    """Problems with the replay capsule's own record of its evidence files."""
    recorded = manifest.get("evidence_digests")
    if not isinstance(recorded, dict) or not recorded:
        return ["the replay capsule's manifest names no evidence digests; its files are not bound"]
    current = evidence_digests(replay_capsule)
    # A YAML key may be a number or a date: as text, it can be sorted and named.
    changed = sorted(
        str(rel)
        for rel, entry in recorded.items()
        if not isinstance(entry, dict)
        or not isinstance(current.get(rel), dict)
        or current[rel].get("sha256") != entry.get("sha256")
    )
    if changed:
        names = ", ".join(changed[:5])
        return [f"the replay capsule's files changed after they were recorded: {names}"]
    return []


def derive_binding(
    original_capsule: Path, replay_capsule: Path, fidelity: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    """The binding of *fidelity* to the two capsules, or ``(None, why it cannot be made)``.

    The replay capsule must name this original and say ``mocked``, and its evidence files must
    still match the digests its manifest records. Never raises.
    """
    try:
        original, original_sha = _capsule_identity(original_capsule, "original")
        replay, replay_sha = _capsule_identity(replay_capsule, "replay")
    except UnsupportedEquivalenceError as exc:
        return None, str(exc)
    run_id, replay_run = original.get("run_id"), replay.get("run_id")
    if not isinstance(run_id, str) or not isinstance(replay_run, str) or not replay_run:
        return None, "a capsule has no run_id"
    if replay.get("replay_of_run_id") != run_id or replay.get("replay_mode") != "mocked":
        return None, "the replay capsule is not a mocked replay of this original run"
    if replay_run == run_id:
        return None, "the replay capsule is the original run itself"
    problems = _evidence_problems(replay_capsule, replay)
    scope = covered_scope(fidelity)
    if problems or scope is None:
        return None, problems[0] if problems else "the fidelity block lists no usable checks"
    return {
        "original_run_id": run_id,
        "original_capsule_sha256": original_sha,
        "replay_run_id": replay_run,
        "replay_capsule_sha256": replay_sha,
        "replay_mode": "mocked",
        "scope": scope,
    }, None


def binding_problems(
    predicate: dict[str, Any],
    replay_capsule: Path | None,
    original_capsule: Path | None = None,
) -> list[str]:
    """Why the record's binding does not match the capsules (empty when it matches).

    The replay capsule is required: its run id, ``capsule.yaml`` digest, mode, ``replay_of_run_id``
    and evidence digests are re-derived, and a seal that does not verify is refused. Mocked replay
    capsules are sealed only on request, so an unsealed one is allowed, except while the NovaSeal
    configuration cannot be used to look for a removed seal; its evidence digests
    already bind the files this comparison read. When *original_capsule* is given, the binding's
    original run id and ``capsule.yaml`` digest must be that capsule's; when it is not, they are
    checked only against the record's own ``run_id`` and ``capsule_hash``.
    """
    if replay_capsule is None:
        return ["the signer needs the replay capsule to check the comparison's binding against"]
    fidelity = predicate.get("fidelity")
    binding = fidelity.get("binding") if isinstance(fidelity, dict) else None
    if not isinstance(binding, dict):
        return ["the record carries no binding of its comparison to the capsules"]
    try:
        replay, replay_sha = _capsule_identity(replay_capsule, "replay")
    except UnsupportedEquivalenceError as exc:
        return [str(exc)]
    problems = _evidence_problems(replay_capsule, replay)
    # As for a replay that serves recordings: a seal that may have been removed is a problem.
    seal = read_capsule_seal(replay_capsule, serving=True)
    if seal.state == "invalid":
        problems.append(f"the replay capsule's seal does not verify (reason: {seal.reason})")
    expected = {
        "replay_run_id": replay.get("run_id"),
        "replay_capsule_sha256": replay_sha,
        "replay_mode": replay.get("replay_mode"),
    }
    if replay.get("replay_of_run_id") != predicate.get("run_id"):
        problems.append("the replay capsule does not name the run this record attests")
    if any(binding.get(k) != v for k, v in expected.items()):
        problems.append("the recorded binding does not match the replay capsule")
    if original_capsule is not None:
        try:
            original, original_sha = _capsule_identity(original_capsule, "original")
        except UnsupportedEquivalenceError as exc:
            return [*problems, str(exc)]
        if (
            binding.get("original_run_id") != original.get("run_id")
            or binding.get("original_capsule_sha256") != original_sha
        ):
            problems.append(
                "the recorded binding does not match the original capsule "
                "(its run id or capsule.yaml changed since the comparison)"
            )
    return problems
