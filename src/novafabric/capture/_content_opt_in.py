"""Store a model-call record without its text unless the run opted in (internal).

``NOVA_CAPTURE_LEVEL=forensic`` is the one existing setting that asks for content.
Records that did not exist before a change to capture (a ``urllib.request`` call, a
reply still unread when an in-process capture ends) use it, so that recording them
stores no prompt or reply text a default run did not store already.
"""
from __future__ import annotations

from typing import Any

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy, _load_key
from novafabric.capture._content_projection import CONTENT_EXT, apply_content_policy
from novafabric.capture.run_settings import run_settings
from novafabric.policies.capture_level import CaptureLevel


def opted_in(writer: Any) -> bool:
    """The run *writer* records started at ``NOVA_CAPTURE_LEVEL=forensic``."""
    return run_settings(writer).level is CaptureLevel.FORENSIC


def without_text(record: dict[str, Any], writer: Any) -> dict[str, Any]:
    """*record* as a run that did not opt in stores it: minimized, with keyed
    commitments when a content-digest key exists (it is read, never created).

    *record* itself for an opted-in run, for a run whose writer has a content policy
    of its own (it projects the record, once) and for a record already projected.
    Raises only ``ContentProjectionError``: the record is then not to be written.
    """
    policy = getattr(writer, "content_policy", None)
    if (policy is not None and not policy.is_legacy) or opted_in(writer):
        return record
    if CONTENT_EXT in (record.get("extensions") or {}):
        return record
    key, key_id, reason = _load_key(None, ())
    return apply_content_policy(record, RunContentPolicy(
        ContentRetention.MINIMIZED, key=key, key_id=key_id, key_unavailable=reason
    ))[0]
