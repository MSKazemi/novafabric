"""What a user may be told about a policy denial.

A decision's reason is free text: an engine failure quotes paths and ``opa`` output, and
an operator's Rego writes whatever it likes. A user is shown a rule id and a sentence
from the fixed set below instead; the reason stays in the audit and server logs.
"""

from __future__ import annotations

_ENGINE_MISSING = (
    "policy.engine_missing",
    "a policy is required and opa is not installed, so the {what} is denied",
)
_ENGINE_ERROR = ("policy.engine_error", "the policy engine could not evaluate the {what} policy")

#: How each engine's own reasons begin. Anything else is the policy's refusal.
_BY_PREFIX: tuple[tuple[str, tuple[str, str]], ...] = (
    ("NOVAFABRIC_POLICY_BUNDLE_PATH is set", _ENGINE_MISSING),
    ("no policy engine is available", _ENGINE_MISSING),
    ("opa sandbox unavailable", _ENGINE_ERROR),
    ("opa eval error", _ENGINE_ERROR),
    ("opa response parse error", _ENGINE_ERROR),
    ("opa eval timed out", ("policy.timeout", "the policy engine did not answer in time")),
    (
        "non-boolean allow",
        ("policy.not_boolean", "the {what} policy did not answer true or false"),
    ),
)
_REFUSED = ("policy.denied", "the {what} policy refused this {what}")


def public_denial(reason: str, *, what: str = "export") -> str:
    """``[rule id]: sentence`` for a denial with *reason*; nothing of *reason* is quoted.

    *what* is the refused action, in our words.
    """
    rule, sentence = next(
        (answer for prefix, answer in _BY_PREFIX if reason.startswith(prefix)), _REFUSED
    )
    return f"[{rule}]: {sentence.format(what=what)}"
