from __future__ import annotations

import uuid

from ._models import PolicyDecision, PolicyInput


#: Actions that are never allowed without a policy engine: the gate is what makes them
#: evidence-backed, so an engine that checks nothing cannot stand in for it.
FAIL_CLOSED_ACTIONS: frozenset[str] = frozenset({"replay_attestation"})


class NoopEngine:
    """Allows everything except :data:`FAIL_CLOSED_ACTIONS`: local mode with no ``opa`` and no
    configured policy bundle."""

    def evaluate(self, input_: PolicyInput) -> PolicyDecision:
        if input_.action in FAIL_CLOSED_ACTIONS:
            return PolicyDecision(
                allow=False,
                reason=(
                    f"no policy engine is available and '{input_.action}' needs one: "
                    "an equivalence claim is not allowed unchecked"
                ),
                decision_id=str(uuid.uuid4()),
            )
        return PolicyDecision(
            allow=True,
            reason="noop-engine: opa not configured",
            decision_id=str(uuid.uuid4()),
        )


class FailClosedEngine:
    """Denies everything, with the reason: a policy was configured but cannot be evaluated.

    Returned by :func:`novafabric.policy.get_policy_engine` when
    ``NOVAFABRIC_POLICY_BUNDLE_PATH`` names the operator's policies but no ``opa``
    binary is on PATH (review X4). A missing binary must not silently open every
    gate those policies close. Every refusal is still a decision with an id, so
    it is audited like any other deny.
    """

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def evaluate(self, input_: PolicyInput) -> PolicyDecision:
        return PolicyDecision(
            allow=False,
            reason=self._reason,
            decision_id=str(uuid.uuid4()),
        )
