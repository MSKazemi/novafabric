"""When a re-performance record carries the comparison its match verdict rests on.

One predicate, shared by everything that signs a ``match`` of ``exact`` or
``semantic-match`` and everything that counts one as support: the signer refuses a record
that fails it, and the safety-case compiler reads a record that fails it as unknown.

Only a ``mocked`` replay compares outputs with the recording (its ``fidelity`` block,
ADR-0321), so the record must say ``mocked`` and carry a ``faithful`` verdict together with
the checks it rests on: every check the replay requires for that verdict
(``REQUIRED_CHECKS`` of ``replay/_fidelity.py``, imported so the two cannot drift) is present
and equal, the exit code and the normalised standard output having been compared with a value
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

from typing import Any

from novafabric.replay import _fidelity
from novafabric.replay._fidelity import ADVISORY_CHECKS, REQUIRED_CHECKS, VERDICT_FAITHFUL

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


def fidelity_backs_match(fidelity: Any) -> bool:
    """True when *fidelity* is a faithful comparison with the required checks agreeing."""
    if not isinstance(fidelity, dict) or fidelity.get("verdict") != VERDICT_FAITHFUL:
        return False
    checks = fidelity.get("checks")
    if not isinstance(checks, list) or not checks or len(checks) > MAX_CHECKS:
        return False
    rows = [_row(c) for c in checks]
    if any(r is None for r in rows):
        return False
    seen: dict[str, tuple[Any, Any, Any]] = {}
    for name, equal, recorded, replayed in (r for r in rows if r is not None):
        if name in ADVISORY_CHECKS:
            continue
        if equal is False:
            return False
        seen[name] = (equal, recorded, replayed)
    for name in REQUIRED_CHECKS:
        if name not in seen:
            return False
        if seen[name][0] is not True and not (seen[name][0] is None and name in _MAY_BE_UNCOMPUTED):
            return False
    return all(
        seen[name][1] is not None and seen[name][2] is not None for name in MUST_AGREE
    )


def comparison_backs_match(predicate: dict[str, Any]) -> bool:
    """True when a re-performance predicate carries the comparison its ``match`` rests on."""
    return (
        predicate.get("match") == "semantic-match"
        and predicate.get("replay_mode") == "mocked"
        and fidelity_backs_match(predicate.get("fidelity"))
    )
