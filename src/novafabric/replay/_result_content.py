"""What a replay result keeps of the values it compared.

A replay compares recorded content: the value an intervention check reads, the
value a schema error quotes, the names of the files the run wrote. A result is
written to disk, printed and served, so by default it holds **keyed digests** of
those values, not the values. A capture level that already stores payloads
(:data:`~novafabric.policies.capture_level.PAYLOAD_LEVELS`) keeps the values, as
it did before. Verdicts are always decided on the real values.

Digests use the installation's content-digest key
(:mod:`novafabric.capture.content_digest`), created on first use. A key that
cannot be used leaves neither the value nor a digest, with a fixed reason. The
key is read only when a value is withheld.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any, Final

from novafabric.capture._content_policy import (
    REASON_KEY_INSECURE,
    REASON_KEY_LOCATION,
    REASON_KEY_MALFORMED,
    REASON_KEY_UNAVAILABLE,
)
from novafabric.capture.content_digest import (
    DIGEST_ALG,
    DigestKeyInsecureError,
    DigestKeyLocationError,
    DigestKeyMalformedError,
    digest_key_id,
    keyed_digest,
    load_or_create_digest_key,
)
from novafabric.capture.run_settings import run_settings
from novafabric.policies.capture_level import PAYLOAD_LEVELS

__all__ = [
    "CHECK_VALUE_DOMAIN",
    "FILE_PATH_DOMAIN",
    "SCHEMA_MESSAGE_DOMAIN",
    "WITHHELD_TEXT",
    "ResultContent",
    "resolve_result_content",
]

_log = logging.getLogger(__name__)

#: One domain for both sides of an intervention check, so equal values compare equal.
CHECK_VALUE_DOMAIN: Final[str] = "replay.result.intervention.check_value.v1"
SCHEMA_MESSAGE_DOMAIN: Final[str] = "replay.result.schema_drift.message.v1"
FILE_PATH_DOMAIN: Final[str] = "replay.result.fidelity.file_path.v1"

#: Written in place of a text field whose value is withheld.
WITHHELD_TEXT: Final[str] = "(withheld)"

_REASON_NO_CANONICAL_FORM: Final[str] = "value has no canonical form"
#: The one schema-error message NovaFabric writes itself; it quotes nothing.
_FIXED_SCHEMA_KEYWORD: Final[str] = "truncated"


class ResultContent:
    """Whether one replay keeps content values, and the digests it writes if not."""

    def __init__(self, keep: bool) -> None:
        #: ``True``: the values are written as they are.
        self.keep = keep
        self._key: bytes | None = None
        self._unavailable: str | None = None

    def digest(self, value: Any, domain: str) -> tuple[dict[str, str] | None, str | None]:
        """``(block, None)``, or ``(None, fixed reason)`` when no digest can be made.

        *value* is digested as JSON, a string included: a failed check must not
        show equal digests for ``"5"`` and ``5``, or ``"null"`` and a missing field.
        """
        key, reason = self._load()
        if key is None:
            return None, reason
        try:
            text = json.dumps(
                value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        except (TypeError, ValueError, RecursionError):
            return None, _REASON_NO_CANONICAL_FORM
        return {
            "alg": DIGEST_ALG,
            "key_id": digest_key_id(key),
            "digest": keyed_digest(key, text, domain=domain),
        }, None

    def add_digest(
        self, target: dict[str, Any], name: str, value: Any, domain: str
    ) -> None:
        """Put the digest of *value* in ``target[name]``, or say why there is none."""
        block, reason = self.digest(value, domain)
        if block is None:
            target["digest_unavailable"] = reason
        else:
            target[name] = block

    def _load(self) -> tuple[bytes | None, str | None]:
        if self._key is None and self._unavailable is None:
            try:
                self._key = load_or_create_digest_key()
            except Exception as exc:  # noqa: BLE001 -- no key means no digest, never the value
                self._unavailable = _reason(exc)
                _log.warning(
                    "replay: content digests unavailable (%s); the values are withheld",
                    self._unavailable,
                )
        return self._key, self._unavailable

    def schema_drift(self, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drift findings with each error message, which quotes the value, withheld."""
        if self.keep:
            return findings
        return [
            {**finding, "errors": [self._schema_error(e) for e in finding.get("errors", [])]}
            for finding in findings
        ]

    def _schema_error(self, error: Mapping[str, Any]) -> dict[str, Any]:
        if error.get("keyword") == _FIXED_SCHEMA_KEYWORD:
            return dict(error)
        message = error.get("message")
        shown = {**error, "message": WITHHELD_TEXT, "content_withheld": True}
        self.add_digest(shown, "message_digest", message, SCHEMA_MESSAGE_DOMAIN)
        return shown


def _reason(exc: BaseException) -> str:
    if isinstance(exc, DigestKeyLocationError):
        return REASON_KEY_LOCATION
    if isinstance(exc, DigestKeyInsecureError):
        return REASON_KEY_INSECURE
    if isinstance(exc, DigestKeyMalformedError):
        return REASON_KEY_MALFORMED
    return REASON_KEY_UNAVAILABLE


def resolve_result_content() -> ResultContent:
    """What this replay keeps: the values only at a level that stores payloads."""
    return ResultContent(keep=run_settings().level in PAYLOAD_LEVELS)
