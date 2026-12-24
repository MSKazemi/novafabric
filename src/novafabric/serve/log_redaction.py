"""Keep the dashboard token out of ``nova serve``'s logs (issue #278).

The dashboard sends its token as ``Authorization: Bearer`` on every ``fetch()``,
but its event stream (an ``EventSource`` cannot set a header), its topology
link and older clients still send ``?token=…``, so a request line can carry it
(evidence downloads use a single-use ``?ticket=`` instead, redacted the same way:
short-lived and spent on use, but still a credential). ``nova serve``
runs uvicorn with its access log off and at ``warning`` level, which records no
request line today. This filter is the second layer: if those loggers are turned
up, or the app is run under another configuration, a ``…token=<value>`` or
``ticket=<value>`` in a log line is written with ``[REDACTED]`` as its value.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from urllib.parse import unquote

from novafabric.capture._url_params import (
    CODE_MIN_CHARS,
    INNER_APOSTROPHE,
    NESTED_CREDENTIAL_PARAMS,
    RECORDED_CREDENTIAL_PARAMS,
    flat_name,
    innermost_name,
)

#: What a redacted value is replaced with.
REDACTED = "[REDACTED]"

#: The loggers uvicorn writes request lines and handshake results to.
UVICORN_LOGGERS: tuple[str, ...] = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")

# A query/form parameter is named like a credential when its name, percent-decoded, ends
# in "token" (token, access_token, id_token, …), "secret" or "password", or is an API key,
# the page key, a ``ticket`` or a name on the capsule scanner's list (``sig``, ``passwd``;
# ``key``, ``code`` and ``auth`` are below). The server accepts none of
# the added names as a URL credential; a client that sends one anyway must not have its
# value logged. A nested name (``user[password]``) goes by its innermost part.
_CREDENTIAL_NAME_RE = re.compile(
    r"[A-Za-z0-9_.-]*(?:token|secret|password|api[_-]?key)|page_key|ticket|"
    + "|".join(re.escape(name) for name in NESTED_CREDENTIAL_PARAMS),
    re.IGNORECASE,
)
#: Names of that list that are often plain, and how long a value under one must be: the
#: scanner's own limits. They count only as a URL parameter (after ``?``, ``&``, ``;`` or
#: ``#``), also a repeated one (``key[]=``), so ``key=tenant-settings`` in a message stays.
_OFTEN_PLAIN = {
    name: {"key": 8, "code": CODE_MIN_CHARS}.get(name, 1)
    for name in RECORDED_CREDENTIAL_PARAMS
    if name not in NESTED_CREDENTIAL_PARAMS
}
# A value runs to the next &, #, whitespace or quote; a parameter starts after one of
# those, at the start of the text, or after ? or ;. An & may be written \\u0026, as some
# JSON encoders do; it is a match of its own here, and names nothing.
_JSON_AMPERSAND = r"\u0026"
_CHUNK_RE = re.compile(
    r"""\\u0026|(?:[^&#\s"'\\]|\\(?!u0026)|""" + INNER_APOSTROPHE + ")+"
)
#: Where a name can start inside a chunk. An apostrophe that belongs to a value (``it's-x``)
#: cannot be told from one that opens a quoted text (``b'token=…'``) until a name is found.
_INNER_START_RE = re.compile(r"[?;']")
#: A form body in quotes can open with an OAuth ``code`` (``b'code=…'``). One without a digit,
#: such as ``CONNECTION_REFUSED``, is an error code there.
_QUOTED_CODE_RE = re.compile(r"code=[^0-9]{0,128}+[0-9]", re.IGNORECASE)
#: A URL in a URL is encoded once per level; decoding stops here.
_MAX_DECODE_ROUNDS = 3


def _decoded(text: str) -> str:
    for _ in range(_MAX_DECODE_ROUNDS):
        once = unquote(text)
        if once == text:
            break
        text = once
    return text


def _names_credential(name: str, value_chars: int, in_url: bool) -> bool:
    least = _OFTEN_PLAIN.get(flat_name(name).lower())
    if least is not None:
        return in_url and value_chars >= least
    return any(_CREDENTIAL_NAME_RE.fullmatch(part) for part in (name, innermost_name(name)))


def _redact_named(chunk: str, in_url: bool = False, quoted: bool = False) -> str:
    """*chunk* with all that follows its first credential-named ``name=`` redacted.

    *in_url*: a separator stands before it, so its first name is a URL parameter too. One
    after an apostrophe is none: a quoted text starts there, as it does when *quoted*.
    """
    start = 0
    while True:
        inner = _INNER_START_RE.search(chunk, start)
        end = inner.start() if inner else len(chunk)
        equals = chunk.find("=", start, end)
        value_chars = len(chunk) - equals - 1
        if equals >= 0 and value_chars and _names_credential(
            _decoded(chunk[start:equals]),
            value_chars,
            in_url or (quoted and _QUOTED_CODE_RE.match(chunk, start) is not None),
        ):
            return chunk[: equals + 1] + REDACTED
        if inner is None:
            return chunk
        start = inner.end()
        quoted = inner[0] == "'"
        in_url = not quoted


def _after_separator(match: re.Match[str]) -> bool:
    return match.string.endswith(("&", "#", _JSON_AMPERSAND), 0, match.start())


def _after_quote(match: re.Match[str]) -> bool:
    return match.string.endswith(("'", '"'), 0, match.start())


def _holds_credential(text: str, in_url: bool = False) -> bool:
    """Whether decoded *text* has a credential parameter; *in_url* as in :func:`_redact_named`."""
    return any(
        _redact_named(
            m.group(), _after_separator(m) or (in_url and m.start() == 0), _after_quote(m)
        )
        != m.group()
        for m in _CHUNK_RE.finditer(text)
    )


def _redact_chunk(match: re.Match[str]) -> str:
    in_url = _after_separator(match)
    chunk = _redact_named(match.group(), in_url, _after_quote(match))
    if "%" not in chunk:
        return chunk
    # A parameter encoded inside a value (a URL in a URL), or behind an encoded "=".
    head, equals, value = chunk.partition("=")
    if equals and _holds_credential(_decoded(head), in_url):
        return REDACTED
    if _holds_credential(_decoded(chunk), in_url) or _holds_credential(_decoded(value)):
        return head + equals + REDACTED if equals else REDACTED
    return chunk


def redact_token_query(text: str) -> str:
    """*text* with the value of every credential-named parameter redacted.

    Percent-encoding does not hide one: names are decoded before they are compared, and
    a value that decodes to such a parameter is redacted whole.
    """
    return _CHUNK_RE.sub(_redact_chunk, text)


def _redact(value: object) -> object:
    return redact_token_query(value) if isinstance(value, str) else value


def redact_record(record: logging.LogRecord) -> None:
    """Redact ``…token=`` values in *record* in place, never leaving it unformattable.

    * Each string arg is redacted where it stands, so the args keep their position
      and type (uvicorn's access formatter unpacks them by position, and the status
      code stays an ``int``).
    * A record without args has its message redacted directly.
    * A record with args is formatted once. If a token value sits in the format
      string itself, the message becomes the redacted *formatted* text and the args
      are cleared. Redacting the format string alone could turn ``token=%s`` into
      ``token=[REDACTED]``, which no longer consumes its arg, so formatting would
      raise and ``logging`` would print the raw args to stderr.
    * A record that cannot be formatted at all becomes one plain, redacted string
      holding the message and the args, so the handler never reaches its error path.
    """
    args = record.args
    if isinstance(args, tuple):
        record.args = tuple(_redact(a) for a in args)
    elif isinstance(args, Mapping):
        record.args = {k: _redact(v) for k, v in args.items()}
    if not record.args:
        if isinstance(record.msg, str):
            record.msg = redact_token_query(record.msg)
        return
    try:
        formatted = record.getMessage()
    except Exception:  # noqa: BLE001 — any formatting error must not reach handleError
        record.msg = redact_token_query(f"{record.msg!s} {record.args!r}")
        record.args = ()
        return
    redacted = redact_token_query(formatted)
    if redacted != formatted:
        record.msg = redacted
        record.args = ()


def _covers(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in prefixes)


class TokenQueryRedactingFilter(logging.Filter):
    """A logging filter that applies :func:`redact_record`. The record is never dropped."""

    def filter(self, record: logging.LogRecord) -> bool:
        redact_record(record)
        return True


#: Marks a record factory this module installed, so a second install is a no-op.
_FACTORY_MARK = "_novafabric_token_redaction_prefixes"


def install_token_redaction(logger_names: Iterable[str] = UVICORN_LOGGERS) -> None:
    """Redact ``…token=`` values in every record of the named loggers and their children.

    Two layers, both idempotent:

    * a :class:`TokenQueryRedactingFilter` on each named logger (logger filters
      survive uvicorn's own ``dictConfig`` call, which replaces handlers, not
      filters), and
    * a wrapper around the log-record factory that redacts any record whose logger
      is one of the names or a child of one (``uvicorn.error.x``). A logger filter
      only sees records logged on that exact logger, so children need this layer.
    """
    names = tuple(logger_names)
    for name in names:
        target = logging.getLogger(name)
        if not any(isinstance(f, TokenQueryRedactingFilter) for f in target.filters):
            target.addFilter(TokenQueryRedactingFilter())

    current = logging.getLogRecordFactory()
    installed: tuple[str, ...] = getattr(current, _FACTORY_MARK, ())
    missing = tuple(n for n in names if n not in installed)
    if not missing:
        return
    prefixes = installed + missing
    inner = getattr(current, "_novafabric_inner_factory", current)

    def _factory(*args: object, **kwargs: object) -> logging.LogRecord:
        record = inner(*args, **kwargs)
        if _covers(record.name, prefixes):
            redact_record(record)
        return record

    setattr(_factory, _FACTORY_MARK, prefixes)
    setattr(_factory, "_novafabric_inner_factory", inner)  # noqa: B010
    logging.setLogRecordFactory(_factory)
