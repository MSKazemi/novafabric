"""Credentials in the request structures that capture records and compares.

A tool definition can carry the credential for the server behind it: an MCP entry's
``authorization`` and ``headers``, Anthropic's ``authorization_token``, a shell tool's
``domain_secrets``. Such a value has no shape a scanner rule must know, so it is
replaced by its key name, before the record is written and before it is committed to a
keyed digest. A rotated token then reads as the same request.

A JSON Schema declares parameters by name (``properties.password``); those
declarations are kept, and only the values a schema states for such a name go.
"""

from __future__ import annotations

import re
from typing import Any

from novafabric.capture._credential_names import credential_name_in
from novafabric.capture.events import _url_for_record
from novafabric.capture.secrets import redact_secrets_in_text

__all__ = ["CREDENTIAL_MARKER", "mask_request_credentials"]

CREDENTIAL_MARKER = "[REDACTED:request-credential]"

#: Credential words the shared list of names leaves out.
_CREDENTIAL_WORDS = frozenset({
    "authorization", "cookie", "bearer", "credential", "credentials", "apikey", "jwt",
})
#: The last word of a key that holds named values: every value goes, the names stay.
_NAMED_VALUE_WORDS = frozenset({"headers", "header", "secrets", "env"})
_NAMED_VALUE_KEYS = frozenset({"env_vars", "envvars", "environment_variables"})
_URL_WORDS = frozenset({"url", "uri", "endpoint"})
#: JSON Schema maps whose keys are names the schema declares.
_SCHEMA_NAME_MAPS = frozenset({
    "properties", "patternProperties", "$defs", "definitions", "dependentSchemas",
})
_SCHEMA_KEYWORDS = frozenset({
    "type", "$ref", "anyOf", "oneOf", "allOf", "properties", "items", "description",
    "enum", "const", "format", "title",
})
#: Where a schema states a value for the name it declares.
_SCHEMA_VALUES = frozenset({"default", "const", "enum", "example", "examples"})

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _words(key: str) -> list[str]:
    return [w for w in _NON_ALNUM.split(_CAMEL.sub("_", key).lower()) if w]


def _holds_named_values(key: str) -> bool:
    words = _words(key)
    return bool(words) and (words[-1] in _NAMED_VALUE_WORDS or key.lower() in _NAMED_VALUE_KEYS)


def _is_credential(key: str) -> bool:
    words = _words(key)
    return (
        credential_name_in(key) is not None
        or words == ["auth"]
        or any(w in _CREDENTIAL_WORDS for w in words)
    )


def _is_token_count(key: str, value: Any) -> bool:
    """``max_token: 100`` is a limit, and hiding it would hide a change to it."""
    return isinstance(value, (int, float)) and credential_name_in(key) == "token"


def _hidden(value: Any) -> Any:
    # ``None``, a flag and an empty value hold no secret, and say what was set.
    if value is None or isinstance(value, bool) or value == "" or value == {} or value == []:
        return value
    return CREDENTIAL_MARKER


def _named_values(value: Any) -> Any:
    """Headers, secrets or environment variables with every value replaced."""
    if isinstance(value, dict):
        return {name: _hidden(item) for name, item in value.items()}
    if not isinstance(value, list):
        return _hidden(value)
    out: list[Any] = []
    for item in value:
        if isinstance(item, dict) and "value" in item:  # {name, value}
            out.append({**item, "value": _hidden(item["value"])})
        elif isinstance(item, (list, tuple)) and len(item) == 2:  # [name, value]
            out.append([item[0], _hidden(item[1])])
        else:
            out.append(_hidden(item))
    return out


def _schema(value: dict[str, Any], *, sensitive: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, item in value.items():
        if sensitive and key in _SCHEMA_VALUES:
            out[key] = _hidden(item)
        else:
            out[key] = mask_request_credentials({key: item})[key]
    return out


def mask_request_credentials(value: Any) -> Any:
    """A copy of a JSON-like request structure without the credentials it holds.

    Idempotent, so an older record can be masked again before it is compared.
    """
    if isinstance(value, list):
        return [mask_request_credentials(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[Any, Any] = {}
    for key, item in value.items():
        name = str(key)
        if name in _SCHEMA_NAME_MAPS and isinstance(item, dict):
            out[key] = {
                declared: _schema(
                    schema,
                    sensitive=_is_credential(str(declared))
                    or _holds_named_values(str(declared)),
                )
                if isinstance(schema, dict) and _SCHEMA_KEYWORDS & schema.keys()
                else mask_request_credentials({declared: schema})[declared]
                for declared, schema in item.items()
            }
        elif _holds_named_values(name):
            out[key] = _named_values(item)
        elif _is_credential(name) and not _is_token_count(name, item):
            out[key] = _hidden(item)
        elif isinstance(item, str) and _words(name)[-1:] and _words(name)[-1] in _URL_WORDS:
            out[key] = redact_secrets_in_text(_url_for_record(item))
        else:
            out[key] = mask_request_credentials(item)
    return out
