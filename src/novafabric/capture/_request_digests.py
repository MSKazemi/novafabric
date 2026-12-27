"""Request settings as a capsule keeps them: one keyed digest each, never the value.

Tool definitions and the settings beside them can carry credentials under any name, in
any shape, so no list of names makes their values safe to store. ``nova diff`` needs
only to know whether a setting changed, which a digest under the installation's
content-digest key answers. Digests made under different keys are not comparable.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from novafabric.capture._jsonable import to_jsonable
from novafabric.capture.content_digest import (
    DIGEST_ALG,
    cached_digest_key,
    digest_key_id,
    keyed_digest,
)
from novafabric.capture.events import _url_for_record
from novafabric.capture.secrets import redact_secrets_in_text

__all__ = ["digest_settings", "read_digests", "without_credentials"]

_log = logging.getLogger(__name__)

#: Fields that hold a credential by the protocol that defines them. Used only so that a
#: rotated one is not a change: a field missed here costs a reported change, never a leak,
#: while a field wrongly listed would hide one.
_CREDENTIAL_FIELDS = frozenset({
    "authorization", "authorization_token", "proxy-authorization", "cookie",
    "x-api-key", "api-key",
})
_URL_FIELDS = frozenset({"url", "server_url"})
_DIGEST = re.compile(r"[0-9A-F]{64}")
#: How :func:`to_jsonable` writes a value it cannot represent. Two different values give
#: the same text, so it must not be digested.
_NO_JSON_FORM = ("<unserializable: ", "<bytes: ")
#: Work allowed per setting (:func:`to_jsonable` units), far above any real tool list.
#: A structure that holds itself would otherwise stall the caller's thread.
_MAX_UNITS = 100_000


def without_credentials(value: Any) -> Any:
    """A copy of a parsed request structure with the values that rotate replaced.

    Only strings are replaced, so a JSON Schema that declares a parameter of the same
    name keeps its declaration.
    """
    if isinstance(value, list):
        return [without_credentials(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[Any, Any] = {}
    for key, item in value.items():
        name = str(key).lower()
        if isinstance(item, str) and name in _CREDENTIAL_FIELDS:
            out[key] = "[credential]"
        elif isinstance(item, str) and name in _URL_FIELDS:
            out[key] = redact_secrets_in_text(_url_for_record(item))
        else:
            out[key] = without_credentials(item)
    return out


def _lossy(value: Any) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and item.startswith(_NO_JSON_FORM):
            return True
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def _digest(key: bytes, name: str, value: Any) -> str | None:
    try:
        plain = to_jsonable(value, budget=[_MAX_UNITS])
        if _lossy(plain):
            return None
        text = json.dumps(
            without_credentials({name: plain}), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False,
        )
        return keyed_digest(key, text, domain=f"native.request.{name}")
    except Exception as exc:  # noqa: BLE001 -- one odd value costs only its digest
        _log.warning("capture: no digest for a request setting (%s)", type(exc).__name__)
        return None


def digest_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """``{alg, key_id, digests}`` of *settings*. Never raises.

    A digest is ``None`` when there is no usable key, or the value has no faithful JSON
    form (a generator or a ``dict_values`` view, which is left unconsumed), or is too
    large to read (a structure that holds itself). The setting
    is then known to be set and cannot be compared.
    """
    digests: dict[str, str | None] = dict.fromkeys(settings)
    key_id = None
    if settings:
        try:
            key = cached_digest_key()
            key_id = digest_key_id(key)
        except Exception as exc:  # noqa: BLE001 -- the record is still written
            _log.warning("capture: no digest for request settings (%s)", type(exc).__name__)
        else:
            for name, value in settings.items():
                digests[name] = _digest(key, name, value)
    return {"alg": DIGEST_ALG, "key_id": key_id, "digests": digests}


def read_digests(value: Any) -> tuple[str | None, dict[str, Any]] | None:
    """``(key_id, digests)`` of what :func:`digest_settings` wrote, else ``None``.

    Anything but a digest in ``digests`` is not that, so a caller that keeps the value
    as content-free can trust it.
    """
    if not isinstance(value, dict) or value.get("alg") != DIGEST_ALG:
        return None
    digests = value.get("digests")
    if not isinstance(digests, dict) or not all(
        item is None or (isinstance(item, str) and _DIGEST.fullmatch(item))
        for item in digests.values()
    ):
        return None
    key_id = value.get("key_id")
    return key_id if isinstance(key_id, str) else None, digests
