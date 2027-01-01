# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""OTLP content defaults: what trace ingest keeps of a span's message content.

By default, OTLP trace ingest keeps span structure and a keyed digest of each
content value, and withholds the content. It follows the capture level
(``NOVA_CAPTURE_LEVEL``, ADR-0066), the same switch the adapter, tool-hook and
record-facade paths consult:

- ``minimal``, ``standard``, unset or unknown: :attr:`ContentMode.DIGEST`.
  Message and choice arrays, system instructions, tool arguments and results,
  any other ``gen_ai.*``/``novafabric.*`` value that is not a number, a boolean
  or a short structural label, and the span status message are replaced by a
  description of their shape (type, item count, roles, finish reasons, part
  types, tool-call ids and names, character counts) and a keyed digest
  (:func:`ContentDigester.block`). The values are not written anywhere.
  Of tool arguments and results (:data:`TOOL_CONTENT_KEYS`, ``gen_ai.tool.arguments``
  and the flattened tool calls and message parts of a message, and every dotted key
  under one, see :func:`is_tool_content`) only type, item count, character count and
  digest are kept, and a number or a boolean is withheld too. It is also withheld under
  every other member of a flattened message, instruction or tool definition.
- ``forensic`` or ``air_gapped``: :attr:`ContentMode.FULL`. Values are stored as
  sent, after the usual credential scan at finalization (ADR-0009), and the
  same fields also get a keyed digest, under :data:`DIGESTS_RECORD_KEY`.

Keyed digests
-------------
A digest block is ``{"alg": "hmac-sha256", "key_id": <16 hex>, "digest": <64
uppercase hex>}``: HMAC-SHA-256 under the installation's content-digest key
(:mod:`novafabric.capture.content_digest`), with the field name as the domain,
so equal bytes in two fields give different digests. A string is digested as its
UTF-8 bytes; any other value as JSON with sorted keys, no spaces and non-ASCII
kept. The key differs per installation, so digests are per installation: two
digests can be compared only when their ``key_id`` is the same.

When the key cannot be read or created, ingest still runs and still withholds
content; each block then says ``"digest": null`` with a fixed ``reason`` (never
a path), and no unkeyed hash is written in its place.

The level is read when ingest runs, never at import. A caller of the Python API
can pass the mode explicitly; there is no per-request switch on the HTTP route,
so an exporter cannot raise what a server keeps.

Span and agent names are identifiers and are kept in both modes, bounded to
:data:`MAX_NAME_CHARS` characters. A name that has to be cut is redacted first:
part of a secret matches no rule.

Apart from reading the key (:func:`resolve_digester`), everything here is a pure
function over decoded attribute values.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Final

from novafabric.capture.content_digest import (
    DIGEST_ALG,
    DigestKeyInsecureError,
    DigestKeyLocationError,
    DigestKeyMalformedError,
    DigestKeyUnavailableError,
    cached_digest_key,
    digest_key_id,
    keyed_digest,
)
from novafabric.otel.content_bridge import redact_text
from novafabric.policies.capture_level import PAYLOAD_LEVELS, CaptureLevelPolicy

__all__ = [
    "DIGESTS_RECORD_KEY",
    "DIGEST_ALG",
    "MAX_LABEL_CHARS",
    "MAX_NAME_CHARS",
    "MAX_REQUEST_NAME_CHARS",
    "MAX_SCANNED_NAME_CHARS",
    "MAX_SUMMARY_ITEMS",
    "STATUS_MESSAGE_FIELD",
    "STRUCTURAL_KEYS",
    "TOOL_CONTENT_KEYS",
    "WITHHELD_ERROR_MESSAGE",
    "WITHHELD_RECORD_KEY",
    "ContentDigester",
    "ContentMode",
    "NameScan",
    "bound_name",
    "canonical_content",
    "describe",
    "field_domain",
    "is_tool_content",
    "keeps_value",
    "resolve_content_mode",
    "resolve_digester",
    "summarize",
    "withheld_name",
]

_log = logging.getLogger(__name__)


class ContentMode(str, Enum):
    """What OTLP trace ingest keeps of message content."""

    #: Span structure and keyed digests; content values withheld (the default).
    DIGEST = "digest"
    #: Content values stored as sent (``NOVA_CAPTURE_LEVEL=forensic``/``air_gapped``),
    #: with keyed digests beside them.
    FULL = "full"


#: Longest span, tool or agent name kept; a longer one is cut to this length.
MAX_NAME_CHARS: Final[int] = 256

#: Longest name searched for secrets. The search takes seconds on a megabyte, so a
#: longer name is withheld unread.
MAX_SCANNED_NAME_CHARS: Final[int] = 4096

#: Characters of names searched for secrets in one request; the same name counts once.
MAX_REQUEST_NAME_CHARS: Final[int] = 128 * 1024

#: Longest role, finish reason, part type, tool-call id or name kept in a summary.
MAX_LABEL_CHARS: Final[int] = 64

#: Items of an array described one by one; past this, ``items_truncated`` is set.
MAX_SUMMARY_ITEMS: Final[int] = 256

#: Upper bound on the values visited when counting the characters of one value.
_MAX_VISITED: Final[int] = 100_000

#: Record key under which a record lists the fields it withheld, with their shape.
WITHHELD_RECORD_KEY: Final[str] = "otlp.content_withheld"

#: Record key under which a ``full``-mode record lists the digests of its stored content.
DIGESTS_RECORD_KEY: Final[str] = "otlp.content_digests"

#: Prefix of every digest domain this module uses.
_DOMAIN_PREFIX: Final[str] = "otlp."

#: Longest field name used as a domain as it is; a longer or unusual one is hashed.
_MAX_DOMAIN_FIELD_CHARS: Final[int] = 200

#: Fixed reasons recorded when no digest could be computed. They never hold a
#: path or an error text, which could name the server's directories.
_REASON_KEY_LOCATION: Final[str] = (
    "content-digest key refused: inside a capsule, Evidence Bundle or replay directory"
)
_REASON_KEY_INSECURE: Final[str] = "content-digest key refused: not a private regular file"
_REASON_KEY_MALFORMED: Final[str] = "content-digest key refused: not 32 bytes"
_REASON_KEY_UNAVAILABLE: Final[str] = "content-digest key cannot be read or created"
_REASON_NO_CANONICAL_FORM: Final[str] = "value has no canonical form"

#: Name used for the span status message among the withheld fields.
STATUS_MESSAGE_FIELD: Final[str] = "status.message"

#: ``error.message`` of an error span whose status message was withheld.
WITHHELD_ERROR_MESSAGE: Final[str] = "span reported STATUS_CODE_ERROR (message withheld)"

#: Langfuse's attributes for the prompt a generation used
#: (https://langfuse.com/integrations/native/opentelemetry). They repeat what the
#: sender stated: ingest does not ask Langfuse, and makes no asset record of them.
SOURCE_PROMPT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "langfuse.observation.prompt.name",
        "langfuse.observation.prompt.version",
        "langfuse.prompt.name",
        "langfuse.prompt.version",
    }
)

#: ``gen_ai.*``/``novafabric.*`` attributes that describe a call rather than carry
#: its content. Their values are kept in both modes when they are short.
STRUCTURAL_KEYS: Final[frozenset[str]] = frozenset(
    {
        "gen_ai.provider.name",
        "gen_ai.conversation.id",
        "gen_ai.output.type",
        "gen_ai.token.type",
        "gen_ai.data_source.id",
        "gen_ai.request.encoding_formats",
        "novafabric.severity_number",
        "novafabric.severity_text",
    }
)

#: The arguments and the result of a tool call. The tool decides what is in them, so a
#: ``role`` or a number there is data, not a label or a measurement.
TOOL_CONTENT_KEYS: Final[frozenset[str]] = frozenset(
    {"gen_ai.tool.call.arguments", "gen_ai.tool.call.result"}
)

#: A sender that flattens a payload puts its members under ``<key>.<member>``.
_TOOL_CONTENT_PREFIXES: Final[tuple[str, ...]] = tuple(f"{key}." for key in TOOL_CONTENT_KEYS)

#: Other names that hold tool arguments or a result: ``gen_ai.tool.arguments`` and the
#: flattened tool calls, function calls and message parts of a message
#: (``gen_ai.completion.0.tool_calls.0.arguments``,
#: ``gen_ai.input.messages.0.parts.0.response``), the name itself and every dotted
#: member of it.
_OTHER_TOOL_CONTENT: Final = re.compile(
    r"gen_ai\.(?:tool|"
    r"(?:(?:input|output)\.messages|completion|prompt)(?:\.[0-9]+)?(?:\.message)?"
    r"(?:\.parts\.[0-9]+|\.tool_calls(?:\.[0-9]+)?(?:\.tool_call)?(?:\.function)?"
    r"|\.function_call))"
    r"\.(?:arguments|args|response|result)(?:\.|\Z)"
)

#: A message, instruction or tool definition flattened into one attribute per member
#: (``gen_ai.prompt.0.content``). The members are what was said or declared, so a
#: number there is not a measurement.
_FLATTENED_CONTENT: Final = re.compile(
    r"gen_ai\.(?:(?:input\.|output\.)?messages|system_instructions"
    r"|tool\.(?:definitions|message)|content\.(?:prompt|completion)"
    r"|(?:prompt|completion)\.[0-9]+)\."
)

#: What stands in a recorded attribute name for an e-mail address, a UUID and a run of
#: hex digits.
MASKED_ADDRESS: Final[str] = "[REDACTED:email]"
MASKED_UUID: Final[str] = "[REDACTED:uuid]"
MASKED_HEX: Final[str] = "[REDACTED:hex]"

#: An e-mail address of ASCII characters, with any further address joined to it by
#: characters an address may hold (``a@x.org_b@y.org``). The part before the first
#: ``@`` is tried only from its first character, so the search takes time in
#: proportion to the name.
_DOMAIN: Final = r"(?:[A-Za-z0-9-]++\.)+[A-Za-z]{2,}"
_ADDRESS: Final = re.compile(
    r"(?<![A-Za-z0-9._%+'-])[A-Za-z0-9._%+'-]++@" + _DOMAIN
    + r"(?:[A-Za-z0-9._%+'-]*+@" + _DOMAIN + r")*"
)

#: A UUID in its hyphenated form, with no letter or digit beside it.
_UUID: Final = re.compile(
    r"(?<![A-Za-z0-9])[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}(?![A-Za-z0-9])"
)

#: A whole run of letters and digits that is 16 or more hex digits. It is tried only
#: from the start of a run, so the search takes time in proportion to the name.
_HEX_RUN: Final = re.compile(r"(?<![A-Za-z0-9])[0-9A-Fa-f]{16,}+(?![A-Za-z0-9])")

#: What :func:`describe` keeps of the shape of an :func:`is_tool_content` value.
_SIZE_KEYS: Final[tuple[str, ...]] = ("type", "count", "chars", "encoding")

#: Key prefixes treated like :data:`STRUCTURAL_KEYS` (token counts and the like).
_STRUCTURAL_PREFIXES: Final[tuple[str, ...]] = ("gen_ai.usage.",)

#: Most items a structural list value may hold and still be kept.
_MAX_STRUCTURAL_ITEMS: Final[int] = 64


def resolve_content_mode(content: ContentMode | str | None = None) -> ContentMode:
    """The content mode for one ingest.

    An explicit *content* wins. ``None`` reads ``NOVA_CAPTURE_LEVEL`` now:
    ``forensic`` and ``air_gapped`` give :attr:`ContentMode.FULL`; every other
    value, unset or unknown, gives :attr:`ContentMode.DIGEST`.

    Raises :class:`ValueError` for an explicit value that is not a mode.
    """
    if content is not None:
        return ContentMode(content)
    level = CaptureLevelPolicy.from_env().level
    return ContentMode.FULL if level in PAYLOAD_LEVELS else ContentMode.DIGEST


# ── keyed digests ──────────────────────────────────────────────────────────


def field_domain(name: str) -> str:
    """The digest domain of a field: ``otlp.<name>``.

    A name that is not printable ASCII without spaces, or is longer than 200
    characters, cannot be a domain as it is; it becomes
    ``otlp.key-sha256.<hex of SHA-256(name)>``, which no ``gen_ai.*``,
    ``novafabric.*`` or ``status.message`` field can equal.
    """
    if (
        0 < len(name) <= _MAX_DOMAIN_FIELD_CHARS
        and name.isascii()
        and name.isprintable()
        and " " not in name
    ):
        return _DOMAIN_PREFIX + name
    hashed = hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{_DOMAIN_PREFIX}key-sha256.{hashed}"


def canonical_content(value: Any) -> str:
    """The text a value is digested as.

    A string is itself (digested as its UTF-8 bytes, no normalisation). Any
    other value is JSON with sorted keys, ``,``/``:`` separators and non-ASCII
    kept. Raises :class:`TypeError` or :class:`ValueError` for a value JSON
    cannot encode (possible only through the Python API).
    """
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class ContentDigester:
    """Computes digest blocks under one key, or records why it cannot.

    The key is left out of ``repr`` so it never reaches a log or a test report.
    """

    key: bytes | None = field(default=None, repr=False)
    #: Public id of the key (:func:`~novafabric.capture.content_digest.digest_key_id`).
    key_id: str | None = None
    #: Fixed reason, when there is no key.
    unavailable: str | None = None

    @classmethod
    def from_key(cls, key: bytes) -> ContentDigester:
        """A digester under *key* (32 bytes; :class:`ValueError` otherwise)."""
        return cls(key=key, key_id=digest_key_id(key))

    def block(self, name: str, value: Any) -> dict[str, Any]:
        """The digest block of *value* in field *name*.

        ``{"alg", "key_id", "digest"}``; when no digest can be computed,
        ``digest`` and ``key_id`` are ``None`` and ``reason`` says why.
        """
        if self.key is None:
            return _no_digest(self.unavailable or _REASON_KEY_UNAVAILABLE)
        try:
            text = canonical_content(value)
        except (TypeError, ValueError):
            return _no_digest(_REASON_NO_CANONICAL_FORM)
        return {
            "alg": DIGEST_ALG,
            "key_id": self.key_id,
            "digest": keyed_digest(self.key, text, domain=field_domain(name)),
        }


def _no_digest(reason: str) -> dict[str, Any]:
    return {"alg": DIGEST_ALG, "key_id": None, "digest": None, "reason": reason}


def _unavailable_reason(exc: Exception) -> str:
    if isinstance(exc, DigestKeyLocationError):
        return _REASON_KEY_LOCATION
    if isinstance(exc, DigestKeyInsecureError):
        return _REASON_KEY_INSECURE
    if isinstance(exc, DigestKeyMalformedError):
        return _REASON_KEY_MALFORMED
    return _REASON_KEY_UNAVAILABLE


def resolve_digester(key: bytes | None = None) -> ContentDigester:
    """The digester for one ingest.

    An explicit *key* wins (32 bytes; :class:`ValueError` otherwise). ``None``
    reads the installation key through
    :func:`~novafabric.capture.content_digest.cached_digest_key`, creating it on
    first use. A key that cannot be read or created does not raise: the
    digester then records a fixed reason, and a WARNING names the cause.
    """
    if key is not None:
        return ContentDigester.from_key(key)
    try:
        installation_key = cached_digest_key()
    except (DigestKeyUnavailableError, OSError) as exc:
        reason = _unavailable_reason(exc)
        _log.warning(
            "OTLP ingest: content digests unavailable (%s); content is still withheld: %s",
            reason,
            exc,
        )
        return ContentDigester(unavailable=reason)
    return ContentDigester.from_key(installation_key)


@dataclass
class NameScan:
    """The search for secrets in the names of one request, bounded in total.

    A name over :data:`MAX_SCANNED_NAME_CHARS`, and one that would take the total
    past :data:`MAX_REQUEST_NAME_CHARS`, is withheld without being read.
    """

    #: Characters searched so far.
    searched: int = 0
    #: Times a name was withheld.
    withheld: int = 0
    _redacted: dict[str, str] = field(default_factory=dict)

    def redact(self, name: str) -> str | None:
        """*name* redacted; ``None``, counted in :attr:`withheld`, when it is not read."""
        if name in self._redacted:
            return self._redacted[name]
        if (
            len(name) > MAX_SCANNED_NAME_CHARS
            or self.searched + len(name) > MAX_REQUEST_NAME_CHARS
        ):
            self.withheld += 1
            return None
        self.searched += len(name)
        safe = self._redacted[name] = redact_text(name)
        return safe

    def bound(self, name: str, *, search_short: bool = False) -> str:
        """*name* cut to :data:`MAX_NAME_CHARS` characters (the last one becomes ``…``).

        A longer name is redacted whole before the cut, a shorter one only with
        *search_short*. A withheld name is replaced by its length.
        """
        safe: str | None = name
        if search_short or len(name) > MAX_NAME_CHARS:
            safe = self.redact(name)
        if safe is None:
            return withheld_name(name)
        return safe if len(safe) <= MAX_NAME_CHARS else safe[: MAX_NAME_CHARS - 1] + "…"


def withheld_name(name: str) -> str:
    """What stands for a name that was not searched for secrets."""
    return f"[withheld: {len(name)} characters]"


def bound_name(name: str) -> str:
    """:meth:`NameScan.bound` for a name on its own, not one of many in a request."""
    return NameScan().bound(name)


def _is_number_or_flag(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float))


def _is_short_structural(value: Any) -> bool:
    if _is_number_or_flag(value):
        return True
    if isinstance(value, str):
        return len(value) <= MAX_NAME_CHARS
    if isinstance(value, list):
        return len(value) <= _MAX_STRUCTURAL_ITEMS and all(
            _is_number_or_flag(v) or (isinstance(v, str) and len(v) <= MAX_LABEL_CHARS)
            for v in value
        )
    return False


def _masked_hex(run: re.Match[str]) -> str:
    # Digits alone are a count or a time, and the letters a-f alone can be words.
    text = run[0]
    return text if text.isdecimal() or text.isalpha() else MASKED_HEX


def _identifiers_masked(text: str) -> str:
    if "@" in text:
        text = _ADDRESS.sub(MASKED_ADDRESS, text)
    return _HEX_RUN.sub(_masked_hex, _UUID.sub(MASKED_UUID, text))


def without_identifiers(name: str, scan: NameScan) -> str:
    """An attribute *name* with each identifier in it replaced by a mark.

    A name is recorded where its value is not, and a sender that flattens a mapping
    writes the mapping's keys into names. Replaced are an e-mail address
    (:data:`MASKED_ADDRESS`), a UUID (:data:`MASKED_UUID`) and a run of 16 or more hex
    digits that holds both a digit and a letter (:data:`MASKED_HEX`). A token of mixed
    letters and digits that is not hex reads like a camel-case name and is left to the
    secret search. A dot is legal before the ``@``, so dotted words before an address
    are masked with it. A tool payload prefix is kept.

    A name with an identifier is searched for secrets first, by *scan*: a mark in the
    middle of a secret would cut the rest of it off from what gives it away. A name that
    *scan* does not read is withheld, and one where the search leaves a part of an
    address is replaced whole. A name with no identifier is returned as it is.
    """
    head = next((p for p in _TOOL_CONTENT_PREFIXES if name.startswith(p)), "")
    rest = name[len(head) :]
    masked = _identifiers_masked(rest)
    if masked == rest:
        return name
    safe = scan.redact(rest)
    if safe is None:
        return head + withheld_name(rest)
    if safe == rest:
        return head + masked
    masked = _identifiers_masked(safe)
    return head + ("[REDACTED]" if "@" in masked else masked)


def is_tool_content(key: str) -> bool:
    """True when *key* holds tool arguments or a tool result, whole or in part."""
    return (
        key in TOOL_CONTENT_KEYS
        or key.startswith(_TOOL_CONTENT_PREFIXES)
        or _OTHER_TOOL_CONTENT.match(key) is not None
    )


def keeps_value(key: str, value: Any) -> bool:
    """True when the value of an attribute with no typed field is kept by default.

    Fail closed: an :func:`is_tool_content` value, and a member of a flattened message,
    instruction or tool definition, is never kept. Of the others, a
    number, a boolean or null is kept; a value under a structural
    key (:data:`STRUCTURAL_KEYS`, :data:`SOURCE_PROMPT_KEYS`, ``gen_ai.usage.*``) is
    kept when it is a short string or a short list of short strings. Every other
    string, array or map is withheld, so a content attribute this mapping does not
    know yet is not stored by default.
    """
    if is_tool_content(key) or _FLATTENED_CONTENT.match(key):
        return False
    if _is_number_or_flag(value):
        return True
    if key in STRUCTURAL_KEYS | SOURCE_PROMPT_KEYS or key.startswith(_STRUCTURAL_PREFIXES):
        return _is_short_structural(value)
    return False


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "other"


def _chars(value: Any) -> int:
    """Characters (code points) in the strings *value* holds, keys excluded.

    Iterative and bounded by :data:`_MAX_VISITED` values, so a deep or wide value
    costs bounded work; past the bound the count is a lower bound.
    """
    total = 0
    stack = [value]
    visited = 0
    while stack and visited < _MAX_VISITED:
        item = stack.pop()
        visited += 1
        if isinstance(item, str):
            total += len(item)
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
    return total


def _label(value: Any) -> str | None:
    """A short identifier-like string (role, finish reason, id, name), else ``None``."""
    if isinstance(value, str) and 0 < len(value) <= MAX_LABEL_CHARS:
        # A label parsed out of JSON text can hold an unpaired surrogate, which
        # a capsule reader cannot encode. It becomes U+FFFD.
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return None


def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping:
            return mapping[key]
    return None


def _tool_calls(message: dict[str, Any]) -> list[dict[str, str]]:
    """Ids and names of the tool calls a message makes (arguments are never read)."""
    found: list[dict[str, str]] = []
    candidates: list[Any] = []
    parts = message.get("parts")
    if isinstance(parts, list):
        candidates.extend(
            p
            for p in parts[:MAX_SUMMARY_ITEMS]
            if isinstance(p, dict) and p.get("type") == "tool_call"
        )
    calls = message.get("tool_calls")
    if isinstance(calls, list):
        candidates.extend(c for c in calls[:MAX_SUMMARY_ITEMS] if isinstance(c, dict))
    for call in candidates[:MAX_SUMMARY_ITEMS]:
        function = call.get("function")
        name = _label(call.get("name"))
        if name is None and isinstance(function, dict):
            name = _label(function.get("name"))
        entry: dict[str, str] = {}
        call_id = _label(call.get("id"))
        if call_id is not None:
            entry["id"] = call_id
        if name is not None:
            entry["name"] = name
        found.append(entry)
    return found


def _describe_item(item: Any) -> dict[str, Any]:
    """The shape of one message or choice: role, finish reason, part types, sizes."""
    out: dict[str, Any] = {"type": _type_name(item), "chars": _chars(item)}
    if not isinstance(item, dict):
        return out
    nested = item.get("message")
    message = nested if isinstance(nested, dict) else item
    role = _label(_first(message, "role", "message.role"))
    if role is not None:
        out["role"] = role
    finish = _label(_first(item, "finish_reason")) or _label(_first(message, "finish_reason"))
    if finish is not None:
        out["finish_reason"] = finish
    parts = message.get("parts")
    if isinstance(parts, list):
        out["part_types"] = [
            (_label(p.get("type")) if isinstance(p, dict) else None) or _type_name(p)
            for p in parts[:MAX_SUMMARY_ITEMS]
        ]
    calls = _tool_calls(message)
    if calls:
        out["tool_calls"] = calls
    return out


def _parse_json_text(text: str) -> Any:
    """*text* parsed as a JSON array or object, or ``None`` when it is not one."""
    stripped = text.lstrip()
    if not stripped.startswith(("[", "{")):
        return None
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, (list, dict)) else None


def summarize(value: Any) -> dict[str, Any]:
    """The shape of a withheld value; nothing of the value itself.

    A string holding a JSON array or object (the usual wire form of message
    attributes) is described as the parsed value, with ``encoding: json``.
    An array gives ``count`` and one description per item for the first
    :data:`MAX_SUMMARY_ITEMS` (``items_truncated`` past that). Labels longer than
    :data:`MAX_LABEL_CHARS` are left out rather than cut.
    """
    encoding: str | None = None
    if isinstance(value, str):
        parsed = _parse_json_text(value)
        if parsed is None:
            return {"type": "string", "chars": len(value)}
        value, encoding = parsed, "json"
    out: dict[str, Any]
    if isinstance(value, list):
        out = {
            "type": "array",
            "count": len(value),
            "chars": _chars(value),
            "items": [_describe_item(v) for v in value[:MAX_SUMMARY_ITEMS]],
        }
        if len(value) > MAX_SUMMARY_ITEMS:
            out["items_truncated"] = True
    else:
        out = _describe_item(value)
    if encoding is not None:
        out["encoding"] = encoding
    return out


def describe(name: str, value: Any, digester: ContentDigester) -> dict[str, Any]:
    """What a record keeps of a withheld value: its shape and its digest block.

    The labels :func:`summarize` finds are those of a message. A tool payload has
    none, so of an :func:`is_tool_content` value only type and size are kept.
    """
    shape = summarize(value)
    if is_tool_content(name):
        shape = {key: shape[key] for key in _SIZE_KEYS if key in shape}
    return {**shape, "digest": digester.block(name, value)}
