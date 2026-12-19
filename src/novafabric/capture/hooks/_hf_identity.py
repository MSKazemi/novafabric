"""What a Hugging Face wire record can honestly say about *which model* ran (HF-02).

The wire hook sees the request, not the response. For a Hugging Face call that leaves three
different questions with three different answers, and the record must not blur them:

* **requested model** -- the ``model`` the caller sent, minus any routing selector. Observed.
* **requested selector** -- the suffix the router accepts on a model id: a policy
  (``:fastest``, ``:cheapest``, ``:preferred``) or an explicit provider (``:groq``). What the
  caller *asked for*, not what happened. (Documented at
  https://huggingface.co/docs/inference-providers/index, checked 2026-10-28.)
* **reported model** -- the model the *reply* names (``model`` of an OpenAI-shaped chat
  completion or chunk). Observed, and only from a reply: it is ``None`` until a recorded
  successful reply of a known shape names one, and never mirrors the request.
* **served provider** -- who ran it. The router selects the provider server-side by default and
  the docs promise no response field that discloses it, so it is ``None`` ("not observed"),
  never guessed -- not from the request's selector, and not from the route it was sent to.

``identity_source`` says which of the two parts were read: ``request_only`` until a reply names
a model, then ``request_and_reply`` (:func:`note_reported_model`). ``gen_ai.response.model`` is
separate: a generic-wire record takes it from the same recorded reply (``_wire_usage``), else it
mirrors the request.
"""
from __future__ import annotations

import re
from typing import Any

IDENTITY_EXT = "io.novafabric.model_identity"
#: ``identity_source`` values: what the block was built from.
REQUEST_ONLY = "request_only"
REQUEST_AND_REPLY = "request_and_reply"
HF_SYSTEM_PREFIX = "huggingface"
_POLICIES = frozenset({"fastest", "cheapest", "preferred"})
#: Provider names the router accepts after ``:``. Any other tail (``:latest``, ``:8b``, ``:fp8``)
#: is part of the model string as sent, not a provider choice, and is left unsplit.
_PROVIDERS = frozenset({
    "auto", "black-forest-labs", "cerebras", "cohere", "fal-ai", "featherless-ai", "fireworks-ai",
    "groq", "hf-inference", "hyperbolic", "nebius", "novita", "nscale", "ovhcloud", "publicai",
    "replicate", "sambanova", "scaleway", "together", "wavespeed", "zai-org",
})
_SELECTOR_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}\Z")
_MAX_MODEL_LEN = 256


def split_selector(model: str) -> tuple[str, str | None, str | None]:
    """``(model, selector, kind)`` where kind is ``policy``, ``explicit_provider`` or ``None``."""
    base, sep, tail = model.rpartition(":")
    if not sep or not base or "/" in tail or "://" in model or not _SELECTOR_RE.match(tail):
        return model, None, None
    if tail not in _POLICIES and tail not in _PROVIDERS:
        return model, None, None
    return base, tail, "policy" if tail in _POLICIES else "explicit_provider"


def identity_extension(gen_ai_system: str, model: Any) -> dict[str, Any] | None:
    """The identity block for a Hugging Face record, or ``None`` for any other system."""
    if not isinstance(gen_ai_system, str) or not gen_ai_system.startswith(HF_SYSTEM_PREFIX):
        return None
    text = model if isinstance(model, str) and model != "unknown" else None
    if text is not None:
        text = text[:_MAX_MODEL_LEN]
    # Only the router has ``:policy`` / ``:provider`` selectors; a dedicated endpoint does not.
    base: str | None = text
    selector: str | None = None
    kind: str | None = None
    if text and gen_ai_system == "huggingface":
        base, selector, kind = split_selector(text)
    return {
        "requested_model": base,
        "requested_selector": selector,
        "selector_kind": kind,
        "reported_model": None,
        "served_provider": None,
        "identity_source": REQUEST_ONLY,
    }


def note_reported_model(record: dict[str, Any], model: Any) -> None:
    """Set the identity block's ``reported_model`` from a reply that names *model*.

    Does nothing unless *record* already carries the Hugging Face identity block (no other
    system gets one) and *model* is a non-empty string; the value is bounded like the
    requested model. ``served_provider`` is not touched. Never raises.
    """
    try:
        extensions = record.get("extensions")
        block = extensions.get(IDENTITY_EXT) if isinstance(extensions, dict) else None
        if not isinstance(block, dict) or not isinstance(model, str) or not model:
            return
        block["reported_model"] = model[:_MAX_MODEL_LEN]
        block["identity_source"] = REQUEST_AND_REPLY
    except Exception:  # noqa: BLE001 -- capture must never fail the workload
        pass
