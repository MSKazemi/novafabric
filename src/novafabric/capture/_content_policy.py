"""Per-run content policy for native capture (internal, experimental).

A run's content policy says what its capsule keeps of model-call and tool-call
content. It is
resolved **once**, when the run starts, from explicit inputs, and is then fixed
for the life of the run's :class:`~novafabric.capture.capsule.CapsuleWriter`:
nothing the workload does later (changing the environment, writing a config
file, starting threads or nested captures) changes the policy of a run that has
already started.

Status: **experimental and not reachable from any entry point.** No CLI flag,
environment variable, configuration key or schema field selects a policy other
than :data:`LEGACY_CONTENT_POLICY`; only Python code that constructs a writer
with an explicit policy can. The other shipped capture paths record exactly what
they did before this module existed; the ``urllib.request`` hook, which is newer,
applies the minimized policy to its own records below ``forensic``.

Retentions
----------
* :attr:`ContentRetention.LEGACY` -- what native capture has always recorded.
  The policy of every run unless a caller asks for the preview.
* :attr:`ContentRetention.MINIMIZED` -- the record keeps its structure (ids,
  timing, model names, token counts, roles, finish reasons, tool-call ids and
  names, character counts) and keyed commitments to the content; the content is
  withheld (:mod:`novafabric.capture._content_projection`).
* :attr:`ContentRetention.FULL` -- the content is stored, with keyed commitments
  beside it. Only the ``forensic`` capture level selects it; ``air_gapped`` does
  not, because consent to store content is never inferred from offline
  operation.

Keyed commitments use the per-installation content-digest key
(:mod:`novafabric.capture.content_digest`), read **without creating it**: the key
must have been provisioned before the run. A key that is missing, unreadable,
refused (wrong mode, link, wrong length, inside an exported directory) or listed
as revoked leaves the policy without a key, and every record of the run then
omits both the content and its commitments, with a fixed reason. There is no
unkeyed fallback and no fallback to storing content.

Precedence when the preview is requested: an explicit *level* argument, else the
``NOVA_CAPTURE_LEVEL`` value in *environ* (read once, here), else ``standard``.
An unknown level is treated as ``standard``. A *ceiling* lowers the result and
can never raise it. Nothing is read from files in the working directory.

No import-time IO. :func:`resolve_run_content_policy` reads the key file only
when the preview is requested.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Final

from novafabric.policies.capture_level import CaptureLevel

__all__ = [
    "LEGACY_CONTENT_POLICY",
    "LEVEL_ENV",
    "MAX_LEVEL_CHARS",
    "REASON_KEY_INSECURE",
    "REASON_KEY_LOCATION",
    "REASON_KEY_MALFORMED",
    "REASON_KEY_MISSING",
    "REASON_KEY_REVOKED",
    "REASON_KEY_UNAVAILABLE",
    "ContentRetention",
    "RunContentPolicy",
    "resolve_run_content_policy",
    "stricter_policy",
]

_log = logging.getLogger(__name__)

#: The existing capture-level variable; read once per resolution, never per call.
LEVEL_ENV: Final[str] = "NOVA_CAPTURE_LEVEL"

#: A level value longer than this is not a level; it resolves as unknown.
MAX_LEVEL_CHARS: Final[int] = 32

#: Fixed reasons recorded when a run has no usable key. They never hold a path or
#: an error text.
REASON_KEY_MISSING: Final[str] = "content-digest key not provisioned"
REASON_KEY_LOCATION: Final[str] = (
    "content-digest key refused: inside a capsule, Evidence Bundle or replay directory"
)
REASON_KEY_INSECURE: Final[str] = "content-digest key refused: not a private regular file"
REASON_KEY_MALFORMED: Final[str] = "content-digest key refused: not 32 bytes"
REASON_KEY_REVOKED: Final[str] = "content-digest key revoked"
REASON_KEY_UNAVAILABLE: Final[str] = "content-digest key cannot be read"


class ContentRetention(str, Enum):
    """What a run's capsule keeps of model-call and tool-call content."""

    LEGACY = "legacy"
    MINIMIZED = "minimized"
    FULL = "full"


@dataclass(frozen=True)
class RunContentPolicy:
    """One run's content policy. Immutable; the key is kept out of ``repr``."""

    retention: ContentRetention
    #: The capture level the policy was resolved from (``None`` for the legacy policy).
    level: CaptureLevel | None = None
    key: bytes | None = field(default=None, repr=False, compare=False)
    #: Public id of the key (first 16 hex characters of its SHA-256), when there is one.
    key_id: str | None = None
    #: Fixed reason the run has no key, when it has none.
    key_unavailable: str | None = None

    @property
    def is_legacy(self) -> bool:
        return self.retention is ContentRetention.LEGACY

    @property
    def has_key(self) -> bool:
        return self.key is not None and self.key_id is not None


#: The policy of every run that does not ask for the preview: nothing changes.
LEGACY_CONTENT_POLICY: Final[RunContentPolicy] = RunContentPolicy(ContentRetention.LEGACY)


def _level(level: CaptureLevel | str | None, environ: Mapping[str, str]) -> CaptureLevel:
    """The level the policy follows; anything that is not exactly a level is ``standard``."""
    if isinstance(level, CaptureLevel):
        return level
    value = level if level is not None else environ.get(LEVEL_ENV)
    if not isinstance(value, str) or len(value) > MAX_LEVEL_CHARS:
        return CaptureLevel.STANDARD
    try:
        return CaptureLevel(value)
    except ValueError:
        return CaptureLevel.STANDARD


def _retention(level: CaptureLevel, ceiling: CaptureLevel | None) -> ContentRetention:
    """``FULL`` only for ``forensic`` under a ceiling that allows it; else ``MINIMIZED``."""
    if level is CaptureLevel.FORENSIC and ceiling in (None, CaptureLevel.FORENSIC):
        return ContentRetention.FULL
    return ContentRetention.MINIMIZED


def key_failure_reason(exc: BaseException) -> str:
    """The fixed text for why the content-digest key cannot be used. Holds no path."""
    from novafabric.capture.content_digest import (
        DigestKeyInsecureError,
        DigestKeyLocationError,
        DigestKeyMalformedError,
        DigestKeyMissingError,
    )

    if isinstance(exc, DigestKeyMissingError):
        return REASON_KEY_MISSING
    if isinstance(exc, DigestKeyLocationError):
        return REASON_KEY_LOCATION
    if isinstance(exc, DigestKeyInsecureError):
        return REASON_KEY_INSECURE
    if isinstance(exc, DigestKeyMalformedError):
        return REASON_KEY_MALFORMED
    return REASON_KEY_UNAVAILABLE


def _load_key(
    key_dir: Path | None, revoked_key_ids: Collection[str]
) -> tuple[bytes | None, str | None, str | None]:
    """``(key, key_id, reason)``: a usable key and its id, or ``None``s and a fixed reason."""
    from novafabric.capture.content_digest import digest_key_id, load_digest_key

    try:
        key = load_digest_key(key_dir)
        key_id = digest_key_id(key)
    except Exception as exc:  # noqa: BLE001 -- any failure means no key, never a fallback
        return None, None, key_failure_reason(exc)
    if key_id in revoked_key_ids:
        return None, None, REASON_KEY_REVOKED
    return key, key_id, None


def resolve_run_content_policy(
    *,
    preview: bool = False,
    level: CaptureLevel | str | None = None,
    environ: Mapping[str, str] | None = None,
    ceiling: CaptureLevel | None = None,
    key_dir: Path | None = None,
    revoked_key_ids: Collection[str] = (),
) -> RunContentPolicy:
    """The content policy of a run that is starting now. Never raises.

    Without *preview* this is :data:`LEGACY_CONTENT_POLICY` and nothing is read.
    With it, the level comes from *level*, else ``NOVA_CAPTURE_LEVEL`` in *environ*
    (default :data:`os.environ`), else ``standard``; only ``forensic`` gives
    :attr:`ContentRetention.FULL`, and a *ceiling* other than ``forensic`` lowers it
    to :attr:`ContentRetention.MINIMIZED`. The key is read from *key_dir* (default
    ``$NOVAFABRIC_HOME``) and is never created; a key whose id is in
    *revoked_key_ids* is not used.
    """
    if not preview:
        return LEGACY_CONTENT_POLICY
    resolved_level = _level(level, os.environ if environ is None else environ)
    retention = _retention(resolved_level, ceiling)
    key, key_id, reason = _load_key(key_dir, revoked_key_ids)
    if reason is not None:
        _log.warning(
            "capture: content commitments are unavailable for this run (%s); "
            "model-call and tool-call content and commitments are omitted",
            reason,
            extra={"nova_event": "capture.content_key_unavailable", "reason": reason},
        )
    return RunContentPolicy(
        retention=retention,
        level=resolved_level,
        key=key,
        key_id=key_id,
        key_unavailable=reason,
    )


def stricter_policy(
    first: RunContentPolicy | None, second: RunContentPolicy | None
) -> RunContentPolicy | None:
    """The one of two policies that stores less; *first* when they store the same.

    ``None`` is a run without a policy, which stores what a legacy one does. A run without a
    key also omits the commitments, so it stores the least.
    """
    def strictness(policy: RunContentPolicy | None) -> int:
        if policy is None:
            return 0
        if policy.is_legacy:
            return 1
        if not policy.has_key:
            return 4
        return 2 if policy.retention is ContentRetention.FULL else 3

    return second if strictness(second) > strictness(first) else first


def allows_unkeyed_digests(writer: Any) -> bool:
    """Whether an adapter may write an unkeyed digest of content into *writer*'s run.

    Only under the legacy policy. Under any other a record may end up withholding its
    content, and an unkeyed digest beside it would still commit to that content.
    """
    policy = getattr(writer, "content_policy", None)
    return policy is None or policy.is_legacy


def withholds_content(writer: Any) -> bool:
    """Whether *writer*'s run has a content policy that keeps content out of the capsule.

    For text that has no record of its own to project, such as the manifest's error
    message. Only a full policy with a usable key stores content.
    """
    policy = getattr(writer, "content_policy", None)
    if policy is None or policy.is_legacy:
        return False
    return not (policy.retention is ContentRetention.FULL and policy.has_key)
