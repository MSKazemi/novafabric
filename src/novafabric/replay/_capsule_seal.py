"""The seal state of a capsule, read before a replay serves from it (ADR-0332).

The verification is the one ``nova verify`` applies to a seal -- signature,
content binding, capsule id -- against the configured NovaSeal profile, so a
``ca_bundle`` there pins the signer; without one the signer is self-asserted.
An unsealed capsule is replayed and labelled; a seal that does not verify, or was
removed with no record explaining it, refuses a serving replay before its command runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


#: Said instead of the generic reason when the signer cannot be checked at all. No path.
_CONFIG_DETAIL = "the NovaSeal configuration could not be loaded; fix novaseal.yaml"


def _load_profile() -> Any:
    from novafabric.trust.novaseal.config import load_signing_profile

    return load_signing_profile()


def read_capsule_seal(capsule_dir: Path, *, serving: bool = False) -> CapsuleSeal:
    """Verify the seal of *capsule_dir*. Never raises.

    *serving* is for a replay that serves the recorded responses (:data:`SERVING_MODES`).
    A capsule without a seal is then ``invalid`` while the NovaSeal configuration cannot be
    used: nothing tells it from one whose seal was removed.
    """
    # Lazy: the export package is large, and a replay needs only its seal gate.
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        seal_verdict,
        seal_verdict_for_reading,
    )

    failed: list[str] = []

    def load() -> Any:
        try:
            return _load_profile()
        except Exception:
            failed.append(_CONFIG_DETAIL)
            raise

    verdict = seal_verdict_for_reading(capsule_dir, _FILES_REPLAY_READS, profile_loader=load)
    if verdict.coverage == "absent":
        if serving and (strict := seal_verdict(capsule_dir)).coverage == "invalid":
            unusable = strict.reason == "seal_config_unusable"
            return CapsuleSeal(
                "invalid", strict.reason, _CONFIG_DETAIL if unusable else strict.detail
            )
        return CapsuleSeal("unsealed")
    if verdict.coverage == "invalid":
        return CapsuleSeal("invalid", verdict.reason, failed[0] if failed else verdict.detail)
    return CapsuleSeal("verified", None if verdict.coverage == "bound" else verdict.reason)
