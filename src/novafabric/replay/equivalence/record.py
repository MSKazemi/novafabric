# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""The verdict of ``nova replay-equivalence check``, from two parsed trajectory documents."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict
from typing import Any

from novafabric.replay.equivalence.canonicalize import RULES_VERSION, ToolCall, canonicalize
from novafabric.replay.equivalence.trajectory import MatchMode, compare

__all__ = ["TrajectoryError", "equivalence_record", "trajectory_calls"]


class TrajectoryError(ValueError):
    """A document is not a trajectory. The message starts with what follows its name."""


def trajectory_calls(document: Any) -> list[ToolCall]:
    """The calls of a parsed trajectory: a JSON array of ``{name, arguments}`` objects.

    Raises:
        TrajectoryError: it is not one.
    """
    if not isinstance(document, list):
        raise TrajectoryError(" must be a JSON array of tool calls.")
    calls: list[ToolCall] = []
    for index, entry in enumerate(document):
        if not isinstance(entry, dict) or "name" not in entry:
            raise TrajectoryError(f"[{index}] must be an object with a 'name'.")
        arguments = entry.get("arguments", {})
        if not isinstance(arguments, dict):
            raise TrajectoryError(f"[{index}].arguments must be an object.")
        calls.append(ToolCall(name=str(entry["name"]), arguments=arguments, index=index))
    return calls


def equivalence_record(
    baseline: list[ToolCall],
    replay: list[ToolCall],
    *,
    mode: MatchMode = MatchMode.ordered,
    tolerance: float = 0.0,
    rules: Iterable[str] | None = None,
    commutable: Iterable[str] = (),
    idempotent: Iterable[str] = (),
    check: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """What ``nova replay-equivalence check`` prints.

    Raises:
        UnknownRuleError: *rules* names a rule that does not exist.
    """
    rules = None if rules is None else list(rules)
    commutable, idempotent = list(commutable), list(idempotent)
    base_canon = canonicalize(baseline, rules=rules, commutable=commutable, idempotent=idempotent)
    replay_canon = canonicalize(replay, rules=rules, commutable=commutable, idempotent=idempotent)
    verdict = compare(
        base_canon.calls, replay_canon.calls, mode=mode, tolerance=tolerance, check=check
    )
    return {
        "equivalent": verdict.equivalent,
        "mode": verdict.mode.value,
        "distance": verdict.distance,
        "tolerance": verdict.tolerance,
        # Recorded so the verdict stays interpretable: a verdict whose
        # canonicalization is unknown cannot be re-derived later.
        "rules_version": RULES_VERSION,
        "rules_applied": list(base_canon.rules_applied),
        "divergent_steps": [asdict(step) for step in verdict.divergent_steps],
    }
