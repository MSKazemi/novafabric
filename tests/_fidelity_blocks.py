"""Fidelity blocks as a mocked replay reports them, built from the replay's own classes."""

from __future__ import annotations

from typing import Any

from novafabric.replay._fidelity import Fidelity, FidelityCheck


def real_faithful_block() -> dict[str, Any]:
    """A faithful block with the shapes a real replay emits: ``null`` checks and an advisory
    difference do not stop a ``faithful`` verdict."""
    fidelity = Fidelity(
        verdict="faithful",
        checks=[
            FidelityCheck("exit_code", True, 0, 0),
            FidelityCheck("stdout_normalized_sha256", True, "sha256:aa", "sha256:aa"),
            FidelityCheck("stdout_sha256", False, "sha256:aa", "sha256:bb"),  # advisory
            FidelityCheck("file_effects", None, None, None, "no record", unrecorded=True),
            FidelityCheck("tool_result_echo", None, None, None, "not recorded"),
            FidelityCheck("tool_call_sequence", True, 2, 2, comparison="per-turn"),
        ],
    )
    return fidelity.as_dict()
