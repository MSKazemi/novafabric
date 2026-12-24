from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator

from novafabric import _bounded_yaml

#: Keys of ``retention-policy.yaml`` that the sweep reads, not :class:`RetentionPolicy`.
_SWEEP_KEYS = frozenset({"bindings", "include_capture_capsules"})
#: A retention policy is a few hundred bytes; anything past this is refused.
MAX_POLICY_BYTES = 1 << 20
_READ_CHUNK = 64 * 1024


class RetentionPolicyFileError(ValueError):
    """The policy entry is not a regular file, or is larger than :data:`MAX_POLICY_BYTES`.

    A ``ValueError``, so every reader that already refuses an unreadable or invalid
    policy (``retention_policy_unavailable``) refuses this one the same way.
    """


def _read_policy_text(path: Path) -> str:
    """Read a policy file without blocking on a FIFO or reading without end.

    The registry gates return every entry named ``retention-policy.yaml``, a special
    file included, "so that reading it fails and the gate refuses". ``read_text``
    did not fail on a FIFO: it waited for a writer forever, so ``nova capsule
    delete``, the deletion-mode check of ``nova retention`` and the finance export
    hung instead of refusing; a link to ``/dev/zero`` read until memory ran out. The file is opened
    ``O_NONBLOCK`` and must be a regular file (a symbolic link to one still works),
    and at most :data:`MAX_POLICY_BYTES` are read.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RetentionPolicyFileError(f"retention policy {path} is not a regular file")
        chunks: list[bytes] = []
        total = 0
        while chunk := os.read(fd, _READ_CHUNK):
            total += len(chunk)
            if total > MAX_POLICY_BYTES:
                raise RetentionPolicyFileError(
                    f"retention policy {path} is larger than {MAX_POLICY_BYTES} bytes"
                )
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks).decode("utf-8")


class LegalHold(BaseModel):
    hold_id: str
    reason: str
    duration_days: int | None = None  # None = indefinite


class RetentionPolicy(BaseModel):
    version: int = 1
    registry: str
    jurisdiction: str = ""
    retention_days: int
    deletion_mode: Literal["defensible", "prohibited"] = "defensible"
    legal_hold_ids: list[str] = []

    @model_validator(mode="before")
    @classmethod
    def _refuse_unknown_keys(cls, data: object) -> object:
        """A misspelt key left its protection off: ``deletion_mod: prohibited``
        read as ``defensible`` and the capsules could be deleted."""
        if isinstance(data, dict):
            unknown = sorted(str(k) for k in set(data) - set(cls.model_fields) - _SWEEP_KEYS)
            if unknown:
                raise ValueError(f"unknown retention policy key(s): {', '.join(unknown)}")
        return data

    @classmethod
    def from_yaml(cls, path: Path) -> "RetentionPolicy":
        """Load a policy file (UTF-8 YAML).

        Raises:
            OSError: the entry cannot be opened (missing, dangling link, permission).
            RetentionPolicyFileError: not a regular file, or too large.
            UnicodeDecodeError, yaml.YAMLError, pydantic.ValidationError: invalid content.
        """
        data = _bounded_yaml.safe_load(_read_policy_text(path))
        return cls.model_validate(data)


class RetentionPolicyEngine:
    """Computes effective retention and enforces deletion rules.

    Effective retention = max(policy.retention_days, max active hold duration).
    An indefinite hold extends retention to INT_MAX effectively.
    """

    def __init__(self, holds: list[LegalHold] | None = None) -> None:
        self._holds = holds or []

    def effective_retention(self, policy: RetentionPolicy) -> int:
        """Return effective retention in days, accounting for active legal holds."""
        active_holds = [h for h in self._holds if h.hold_id in policy.legal_hold_ids]
        indefinite = any(h.duration_days is None for h in active_holds)
        if indefinite:
            return 10**9  # effectively infinite; no actual deletion window
        hold_days = [h.duration_days for h in active_holds if h.duration_days is not None]
        if hold_days:
            return max(policy.retention_days, max(hold_days))
        return policy.retention_days

    def can_delete(self, policy: RetentionPolicy, age_days: int) -> tuple[bool, str]:
        """Return (allowed, reason). age_days = days since the capsule was written.

        Returns (True, "") if deletion is allowed.
        Returns (False, reason) if deletion is blocked.
        """
        if policy.deletion_mode == "prohibited":
            return False, "deletion_mode=prohibited: capsules in this registry are never deleted"
        active_holds = [h for h in self._holds if h.hold_id in policy.legal_hold_ids]
        if active_holds:
            hold_ids = [h.hold_id for h in active_holds]
            return False, f"active legal holds prevent deletion: {hold_ids}"
        effective = self.effective_retention(policy)
        if age_days < effective:
            return (
                False,
                f"retention window not expired ({age_days} days elapsed, {effective} required)",
            )
        return True, ""
