"""The seal state of a capsule, read before a replay serves from it (ADR-0332).

The verification is the one ``nova verify`` applies to a seal -- signature,
content binding, capsule id -- against the configured NovaSeal profile, so a
``ca_bundle`` there pins the signer; without one the signer is self-asserted.
An unsealed capsule is replayed and labelled; a seal that is present and does
not verify refuses a serving replay before its command runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric.trust.novaseal.capsule_verify import capsule_seal_verdict

#: The modes that serve recorded responses to a re-run command.
SERVING_MODES = frozenset({"mocked", "intervention"})

#: Files a replay reads: one the seal does not name is said beside ``verified``.
_FILES_REPLAY_READS = (
    "model-calls.jsonl", "tool-calls.jsonl", "replay.yaml", "env.lock",
    "file-effects.json", "redaction-proof.json", "outputs/stdout.txt",
    "outputs/stderr.txt",
)


@dataclass(frozen=True)
class CapsuleSeal:
    state: str  # "verified" | "unsealed" | "invalid"
    #: A ``SEAL_REASONS`` code: why it is ``invalid``, or what a ``verified``
    #: seal leaves out (``unbound_files``, ``no_evidence_digests``).
    reason: str | None = None
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        out = {"state": self.state}
        if self.reason:
            out["reason"] = self.reason
        return out


def _load_profile() -> Any:
    from novafabric.trust.novaseal.config import load_signing_profile

    return load_signing_profile()


def read_capsule_seal(capsule_dir: Path) -> CapsuleSeal:
    """Verify the seal of *capsule_dir*. Never raises."""
    verdict = capsule_seal_verdict(
        capsule_dir, must_cover=_FILES_REPLAY_READS, profile_loader=_load_profile
    )
    if verdict.coverage == "absent":
        return CapsuleSeal("unsealed")
    if verdict.coverage == "invalid":
        return CapsuleSeal("invalid", verdict.reason, verdict.detail)
    return CapsuleSeal("verified", None if verdict.coverage == "bound" else verdict.reason)
