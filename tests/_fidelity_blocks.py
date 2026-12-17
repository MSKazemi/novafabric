"""Fidelity blocks as a mocked replay reports them, built from the replay's own classes.

The blocks name every check the replay requires for a ``faithful`` verdict
(``REQUIRED_CHECKS``), so they follow the replay module's contract whichever version of it
is installed; only keyword fields both versions of ``FidelityCheck`` have are used.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from novafabric.replay._fidelity import REQUIRED_CHECKS, Fidelity, FidelityCheck

_FIELDS = {f.name for f in dataclasses.fields(FidelityCheck)}


def _check(name: str, equal: bool | None, recorded: Any, replayed: Any, **extra: Any) -> Any:
    kept = {k: v for k, v in extra.items() if k in _FIELDS}
    return FidelityCheck(name, equal, recorded, replayed, **kept)


def required_checks() -> list[Any]:
    """Every required check, compared and equal."""
    values = {
        "exit_code": (0, 0),
        "stdout_normalized_sha256": ("sha256:aa", "sha256:aa"),
    }
    out = []
    for name in REQUIRED_CHECKS:
        recorded, replayed = values.get(name, (1, 1))
        extra = {"finding": "matched"} if name == "file_effects" else {}
        out.append(_check(name, True, recorded, replayed, **extra))
    return out


def real_faithful_block() -> dict[str, Any]:
    """A faithful block with the shapes a real replay emits: a report-only check that was not
    computed (``null``) and an advisory difference do not stop a ``faithful`` verdict."""
    fidelity = Fidelity(
        verdict="faithful",
        checks=[
            *required_checks(),
            _check("stdout_sha256", False, "sha256:aa", "sha256:bb"),  # advisory
            _check("tool_result_echo", None, None, None, note="not recorded"),
            _check("tool_call_sequence", True, 2, 2, comparison="per-turn"),
        ],
    )
    return fidelity.as_dict()


def agreeing_rows() -> dict[str, Any]:
    """The same comparison as the rows a signed record stores: ``[name, equal, recorded, replayed]``."""
    return {
        "verdict": "faithful",
        "checks": [[c.name, c.equal, c.recorded, c.replayed] for c in required_checks()],
    }


def bound(
    fidelity: dict[str, Any], *, run_id: str, capsule_hash: str, **changes: Any
) -> dict[str, Any]:
    """*fidelity* with the binding a signed record carries: the original run and capsule it
    was computed for, a replay capsule, and the scope its rows show."""
    from novafabric.evidence.comparison_support import covered_scope

    binding = {
        "original_run_id": run_id,
        "original_capsule_sha256": capsule_hash.removeprefix("sha256:"),
        "replay_run_id": f"replay-of-{run_id}",
        "replay_capsule_sha256": "ee" * 32,
        "replay_mode": "mocked",
        "scope": covered_scope(fidelity),
    }
    binding.update(changes)
    return {**fidelity, "binding": binding}
