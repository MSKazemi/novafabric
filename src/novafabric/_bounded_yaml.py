"""The one YAML loader: ``yaml.SafeLoader`` with limits on how large a document may be.

Every YAML read in NovaFabric goes through :func:`safe_load` (or passes
:class:`BoundedSafeLoader` to PyYAML). It loads what ``yaml.safe_load`` loads,
including anchors, aliases and merge keys (``yaml.dump`` writes an anchor when one
list or mapping appears twice), within these limits, checked on the composed node
graph before any value is built:

* content repeated by aliases and merge keys may add at most
  :data:`MAX_ALIAS_EXPANSION` units (nodes plus scalar characters), or as many
  units as the document itself holds when that is more;
* collections may nest at most :data:`MAX_DEPTH` levels, aliases followed;
* a node may not contain itself.

:func:`safe_load_capsule` differs in one way, and is for capsule manifests only:
a timestamp or date loads as the text written, not as ``datetime``/``date``, so
``created_at: 2026-07-24T10:00:00Z`` reads the same quoted or unquoted, like the
JSON of a signed manifest. :func:`safe_load` keeps YAML's native types.

:func:`safe_load_sealed_capsule` is :func:`safe_load_capsule` for a manifest that is
checked against a signature: it also refuses a mapping that repeats a key.

A document without aliases is limited by the depth rule only, whatever its size.
A refused document raises :class:`YamlLimitError`, a ``yaml.YAMLError``, so a
caller that refuses unreadable YAML refuses it too. The depth rule raises the
subclass :class:`YamlDepthError`, which is also a ``RecursionError``, so a caller
that already answers for over-deep nesting keeps its own message.

A text of up to :data:`_KEPT_TEXT_CHARS` characters that loaded is kept, parsed, for the
next time the very same text is read: a server lists the same manifests again and again,
and parsing them was nearly all of the work. What is kept depends on the text alone, never
on a file's name or time, so the file is still read each time and a changed file is
parsed. Each caller gets a copy of its own.

A text over that length is read by libyaml's parser where it can be: only when it is
printable ASCII and line feeds and holds nothing the two parsers may read differently
(see :func:`_load_large`). The same constructors build the values and the depth rule is
the same. Anything else, and every document that fails, is read by
:class:`BoundedSafeLoader` as before, so what is refused and what an error says do not
change. PyYAML's own parser took minutes on a manifest at the size limit.

An error names the line, the column and what is wrong, and never quotes the document: a
broken line may hold a secret, and callers print and log what the error says. A value that
is not of its type (``2026-13-45``, ``!!int x``) raises :class:`YamlValueError`.
"""

from __future__ import annotations

import hashlib
import logging
import pickle
import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import IO, Any

import yaml

__all__ = [
    "MAX_ALIAS_EXPANSION",
    "MAX_DEPTH",
    "BoundedSafeLoader",
    "CapsuleManifestLoader",
    "YamlDepthError",
    "YamlLimitError",
    "YamlValueError",
    "safe_load",
    "safe_load_capsule",
    "safe_load_sealed_capsule",
    "top_level_texts",
]

#: Units (nodes plus scalar characters) that aliases and merge keys may add.
MAX_ALIAS_EXPANSION = 250_000

#: Levels of nesting a document may reach.
MAX_DEPTH = 100

#: Ceiling for the running size sum, so it stays a machine-sized integer.
_SIZE_CEILING = 2**62

#: Longest text whose value is kept, and the most bytes and values kept in all. An entry
#: costs some 300 bytes besides its value, which only the number of entries bounds.
_KEPT_TEXT_CHARS = 65_536
_KEPT_BYTES = 16_000_000
_KEPT_ENTRIES = 10_000

_log = logging.getLogger(__name__)


class YamlLimitError(yaml.YAMLError):
    """A YAML document is larger or deeper than NovaFabric reads."""


class YamlDepthError(YamlLimitError, RecursionError):
    """A YAML document nests deeper than NovaFabric reads."""


class YamlValueError(yaml.constructor.ConstructorError, ValueError):
    """A value is not of its type, such as a date that names no day.

    PyYAML lets the ``ValueError``, ``KeyError`` or ``AttributeError`` of the conversion
    through, which quotes the value and names no line.
    """


#: The names PyYAML gives its tokens in ``<...>`` (``yaml.tokens``). A list, not a form:
#: a tag is percent-decoded, so a document can write any words between angle brackets.
_TOKEN_NAMES = (
    "alias",
    "anchor",
    "block end",
    "block mapping start",
    "block sequence start",
    "directive",
    "document end",
    "document start",
    "scalar",
    "stream end",
    "stream start",
    "tag",
)

#: What PyYAML's messages quote of their own: a token (``'<block end>'``) or a sign
#: (``':'``). A sign can also be the one character it found, which gives nothing away.
_OWN_QUOTE = re.compile(
    rf"""'(?:<(?:{"|".join(_TOKEN_NAMES)})>|[^\w\s'\\]| |\\t)'"""
)


def _without_content(message: str | None) -> str | None:
    """*message* up to the first thing it quotes from the document."""
    if message is None:
        return None
    at = 0
    while (quote := re.search("['\"]", message[at:])) is not None:
        at += quote.start()
        own = _OWN_QUOTE.match(message, at)
        if own is None:
            return f"{message[:at]}[not shown]"
        at = own.end()
    return message


def _hide_content(exc: yaml.YAMLError) -> None:
    """Take out of a PyYAML error what it quotes; an error of our own is left as it is."""
    if isinstance(exc, yaml.MarkedYAMLError) and type(exc).__module__.startswith("yaml."):
        exc.context = _without_content(exc.context)
        exc.problem = _without_content(exc.problem)
        exc.args = (exc.context, exc.context_mark, exc.problem, exc.problem_mark)  # its repr
        exc.__context__ = None  # for some, the decoding error that holds the text


def _refuse(reason: str, error: type[YamlLimitError] = YamlLimitError) -> YamlLimitError:
    _log.warning("yaml_document_refused", extra={"reason": reason})
    return error(f"YAML document refused: {reason}")


def _too_deep() -> YamlLimitError:
    return _refuse(f"it is nested too deeply (more than {MAX_DEPTH} levels)", YamlDepthError)


def _children(node: yaml.Node) -> list[yaml.Node]:
    if isinstance(node, yaml.SequenceNode):
        return list(node.value)
    if isinstance(node, yaml.MappingNode):
        return [part for pair in node.value for part in pair]
    return []


def _check_expansion(root: yaml.Node) -> None:
    """Apply the module limits to the node graph under *root*.

    Each distinct node is measured once, so the cost follows the size of the
    text, not the size of what it expands to. Iterative: an alias chain can be
    far deeper than the text nests.
    """
    measured: dict[int, tuple[int, int]] = {}  # id(node) -> (expanded size, depth)
    ancestors: set[int] = set()
    distinct_size = 0
    stack = [root]
    while stack:
        node = stack[-1]
        key = id(node)
        if key in measured:
            stack.pop()
            continue
        children = _children(node)
        if key not in ancestors:
            ancestors.add(key)
            for child in children:
                if id(child) in measured:
                    continue
                if id(child) in ancestors:
                    raise _refuse("a node contains itself through an alias")
                stack.append(child)
            continue
        stack.pop()
        ancestors.discard(key)
        own = 1 + (len(node.value) if isinstance(node, yaml.ScalarNode) else 0)
        size, depth = own, 1
        for child in children:
            child_size, child_depth = measured[id(child)]
            size = min(size + child_size, _SIZE_CEILING)
            depth = max(depth, child_depth + 1)
        if depth > MAX_DEPTH:
            raise _too_deep()
        measured[key] = (size, depth)
        distinct_size += own
    added = measured[id(root)][0] - distinct_size
    if added > max(MAX_ALIAS_EXPANSION, distinct_size):
        raise _refuse("its aliases and merge keys repeat too much content")


class BoundedSafeLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that enforces the module limits."""

    def __init__(self, stream: str | bytes | IO[str] | IO[bytes]) -> None:
        super().__init__(stream)
        self._level = 0

    def get_mark(self) -> yaml.Mark:
        # Without the text around it, which PyYAML would print under the message.
        return yaml.Mark(self.name, self.index, self.line, self.column, None, 0)

    def update(self, length: int) -> None:
        try:
            super().update(length)
        except yaml.reader.ReaderError as exc:
            exc.__context__ = None  # the decoding error, which holds all the bytes
            raise

    def get_single_node(self) -> Any:
        try:
            return super().get_single_node()
        except yaml.YAMLError as exc:
            _hide_content(exc)
            raise

    def construct_document(self, node: Any) -> Any:
        try:
            return super().construct_document(node)
        except yaml.YAMLError as exc:
            _hide_content(exc)
            raise

    def compose_node(self, parent: Any, index: Any) -> Any:
        # The composer recurses, so depth is bounded while composing too.
        self._level += 1
        if self._level > MAX_DEPTH:
            raise _too_deep()
        node = super().compose_node(parent, index)
        self._level -= 1
        return node

    def compose_document(self) -> Any:
        node = super().compose_document()
        if node is not None:
            _check_expansion(node)
        return node


def _checked(type_name: str) -> Callable[[yaml.SafeLoader, Any], Any]:
    """PyYAML's constructor of a scalar type, with :class:`YamlValueError` for its failures."""
    construct = yaml.SafeLoader.yaml_constructors[f"tag:yaml.org,2002:{type_name}"]

    def checked(loader: yaml.SafeLoader, node: Any) -> Any:
        try:
            return construct(loader, node)
        except (ValueError, LookupError, AttributeError, ArithmeticError):
            pass
        # Outside the handler, so that the error it replaces is not kept as its context.
        raise YamlValueError(
            None, None, f"found a value that is not of its type, {type_name}", node.start_mark
        )

    return checked


for _name in ("bool", "int", "float", "timestamp"):
    BoundedSafeLoader.add_constructor(f"tag:yaml.org,2002:{_name}", _checked(_name))


_Key = tuple[type[BoundedSafeLoader], type, bytes, int, int]
#: The pickled values of texts read before, the least recently read first. Pickled, as a
#: copy is cheap to make and a caller that changes its own cannot reach another's.
_kept: OrderedDict[_Key, bytes] = OrderedDict()
_kept_bytes = 0
#: Only ever tried, never waited for: a child forked while another thread holds it, or a
#: signal handler that interrupts its holder, would wait forever. Busy means "not kept".
_kept_lock = threading.Lock()


#: libyaml's parser for :func:`_load_large`; ``None`` without the binding.
_LARGE_PARSER: Any = getattr(yaml, "CSafeLoader", None)

#: A character for which the two parsers are not known to agree: anything but printable
#: ASCII and the line feed (tabs, other line breaks, a byte order mark, controls).
_NOT_ALIKE = re.compile(r"[^\n -~]")

#: "No value": the text is left to the loader, or a mapping waits for its next key.
_NOT_READ: Any = object()

_STR_TAG = "tag:yaml.org,2002:str"


class _Unalike(Exception):
    """A document holds something that is left to :class:`BoundedSafeLoader`."""


def _build(text: str, loader: Any) -> Any:
    """The value of *text* from libyaml's events, without a node graph.

    Iterative, so nesting costs no stack. Nothing that PyYAML's parser and libyaml may
    read differently is taken: anchors, aliases, tags, directives, block scalars, a
    ``?`` in an unquoted scalar, an unquoted one inside ``[]``/``{}`` that is empty or holds
    ``:`` or ``#``, a merge or value key, a collection as a key, a second document.
    """
    constructors = loader.yaml_constructors
    plain: dict[str, Any] = {}  # immutable values of unquoted scalars already built
    open_nodes: list[Any] = []
    keys: list[Any] = []  # for each open collection, the key that waits for its value
    root: Any = None
    documents = flow = 0
    events: Any = yaml.parse(text, Loader=_LARGE_PARSER)
    for event in events:
        kind = type(event)
        if kind is yaml.ScalarEvent:
            if event.anchor is not None or event.tag is not None or len(open_nodes) >= MAX_DEPTH:
                raise _Unalike
            value = event.value
            if not event.style:
                if "?" in value or (flow and (not value or ":" in value or "#" in value)):
                    raise _Unalike
                built = plain.get(value, _NOT_READ)
                if built is _NOT_READ:
                    tag = loader.resolve(yaml.ScalarNode, value, (True, False))
                    if tag == _STR_TAG:
                        built = value
                    else:
                        construct = constructors.get(tag)
                        if construct is None:  # a merge or value key
                            raise _Unalike
                        built = construct(loader, yaml.ScalarNode(tag, value))
                    # A date is not kept: a writer marks one object met twice with an alias.
                    if type(built) in (str, int, bool, float, type(None)):
                        plain[value] = built
                value = built
            elif event.style not in ("'", '"'):
                raise _Unalike
        elif kind is yaml.SequenceStartEvent or kind is yaml.MappingStartEvent:
            if event.anchor is not None or event.tag is not None or len(open_nodes) >= MAX_DEPTH:
                raise _Unalike
            value = [] if kind is yaml.SequenceStartEvent else {}
        elif kind is yaml.SequenceEndEvent or kind is yaml.MappingEndEvent:
            open_nodes.pop()
            keys.pop()
            flow -= bool(flow)  # all that is inside [] or {} is written that way too
            continue
        elif kind is yaml.DocumentStartEvent:
            documents += 1
            if documents > 1 or event.version is not None or event.tags:
                raise _Unalike
            continue
        elif kind is yaml.AliasEvent:
            raise _Unalike
        else:
            continue
        if not open_nodes:
            root = value
        elif type(open_nodes[-1]) is list:
            open_nodes[-1].append(value)
        elif keys[-1] is _NOT_READ:
            # A repeated key goes to the loader, which keeps the last value or refuses.
            if type(value) is list or type(value) is dict or value in open_nodes[-1]:
                raise _Unalike
            keys[-1] = value
        else:
            open_nodes[-1][keys[-1]] = value
            keys[-1] = _NOT_READ
        if kind is not yaml.ScalarEvent:
            open_nodes.append(value)
            keys.append(_NOT_READ)
            flow += bool(flow or event.flow_style)
    return root


def _load_large(stream: str | bytes, loader_class: type[BoundedSafeLoader]) -> Any:
    """The value of *stream* read with libyaml, or ``_NOT_READ`` to leave it to the loader."""
    if _LARGE_PARSER is None:
        return _NOT_READ
    try:
        text = stream if isinstance(stream, str) else stream.decode("ascii")
    except UnicodeDecodeError:
        return _NOT_READ
    if _NOT_ALIKE.search(text) is not None:
        return _NOT_READ
    loader = loader_class("")  # for its resolvers and constructors
    try:
        return _build(text, loader)
    except (_Unalike, yaml.YAMLError, ValueError, LookupError, TypeError, AttributeError):
        return _NOT_READ  # the loader reads it, and words the refusal if there is one
    finally:
        loader.dispose()


def _load(stream: str | bytes | IO[str] | IO[bytes], loader_class: type[BoundedSafeLoader]) -> Any:
    global _kept_bytes
    key: _Key | None = None
    if isinstance(stream, (str, bytes)) and len(stream) <= _KEPT_TEXT_CHARS:
        raw = stream if isinstance(stream, bytes) else stream.encode("utf-8", "surrogatepass")
        # The limits are part of the key: they decide whether a text loads at all.
        digest = hashlib.sha256(raw).digest()
        key = (loader_class, type(stream), digest, MAX_DEPTH, MAX_ALIAS_EXPANSION)
        found = None
        if _kept_lock.acquire(blocking=False):
            try:
                found = _kept.get(key)
                if found is not None:
                    _kept.move_to_end(key)
            finally:
                _kept_lock.release()
        if found is not None:
            return pickle.loads(found)  # noqa: S301 -- written below, never read from a file
    elif isinstance(stream, (str, bytes)):
        value = _load_large(stream, loader_class)
        if value is not _NOT_READ:
            return value
    loader = loader_class(stream)
    try:
        value = loader.get_single_data()
    finally:
        loader.dispose()
    if key is not None:
        kept = pickle.dumps(value, pickle.HIGHEST_PROTOCOL)
        if _kept_lock.acquire(blocking=False):
            try:
                if len(kept) <= _KEPT_BYTES and key not in _kept:
                    _kept[key] = kept
                    _kept_bytes += len(kept)
                    while _kept_bytes > _KEPT_BYTES or len(_kept) > _KEPT_ENTRIES:
                        _kept_bytes -= len(_kept.popitem(last=False)[1])
            finally:
                _kept_lock.release()
    return value


def safe_load(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """``yaml.safe_load`` with the limits of :class:`BoundedSafeLoader`.

    Raises:
        YamlLimitError: the document exceeds a limit.
        yaml.YAMLError: the document is not valid YAML.
    """
    return _load(stream, BoundedSafeLoader)


class CapsuleManifestLoader(BoundedSafeLoader):
    """:class:`BoundedSafeLoader` that leaves timestamps and dates as their text."""


def _timestamp_as_text(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> str:
    # Built first and dropped: a value that names no instant must keep failing.
    BoundedSafeLoader.yaml_constructors["tag:yaml.org,2002:timestamp"](loader, node)
    return str(loader.construct_scalar(node))


CapsuleManifestLoader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp_as_text)


def safe_load_capsule(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """:func:`safe_load` for a capsule manifest: the same limits, dates as text."""
    return _load(stream, CapsuleManifestLoader)


class _UniqueKeyManifestLoader(CapsuleManifestLoader):
    """:class:`CapsuleManifestLoader` that refuses a repeated key and a merge key."""

    def compose_mapping_node(self, anchor: Any) -> Any:
        # Both say one thing on a line of the file and another in what is read: a merge
        # key adds values that a key of the mapping then silently overrides.
        node = super().compose_mapping_node(anchor)
        seen: set[tuple[str, str]] = set()
        for key, _value in node.value:
            if key.tag == "tag:yaml.org,2002:merge":
                raise yaml.composer.ComposerError(
                    None, None, "found a merge key", key.start_mark
                )
            if not isinstance(key, yaml.ScalarNode):
                continue
            if (key.tag, key.value) in seen:
                raise yaml.composer.ComposerError(
                    None, None, "found a repeated key", key.start_mark
                )
            seen.add((key.tag, key.value))
        return node


def safe_load_sealed_capsule(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """:func:`safe_load_capsule` that also refuses a repeated mapping key and a merge key.

    NovaFabric writes neither, and either one lets the file show what is not read.

    Raises:
        yaml.YAMLError: the document is not valid YAML, or a mapping has such a key.
    """
    return _load(stream, _UniqueKeyManifestLoader)


#: libyaml's parser, about ten times as fast, where PyYAML has it.
_EventLoader: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _may_fail(plain: str) -> bool:
    """Whether the loader may refuse this unquoted scalar: a date, an odd number, a merge."""
    return (
        plain in ("=", "<<")
        or len(plain) > 4_000
        or "?" in plain
        or plain.endswith("_")
        or (plain[:1].isdigit() and "-" in plain[1:])
    )


def top_level_texts(text: str, names: frozenset[str]) -> dict[str, str] | None:
    """The values of the keys *names* of a manifest, read without building the document.

    The whole text is checked to be valid YAML. ``None`` when only
    :func:`safe_load_capsule` can tell what it holds (anchors, tags, a value that is not
    plain text, nesting over the limit).

    Raises:
        yaml.YAMLError: the document is not valid YAML.
    """
    found: dict[str, str] = {}
    # Where PyYAML's own parser refuses more than libyaml does.
    clear = not any(odd in text for odd in ("\t", "|#", ">#", "\ufeff"))
    documents = 0
    #: For each open collection: whether a key of it comes next; None in a list.
    open_nodes: list[bool | None] = []
    wanted: str | None = None
    # To the end even when it is not clear: a syntax error further down must still raise.
    for event in yaml.parse(text, Loader=_EventLoader):
        if isinstance(event, yaml.DocumentStartEvent):
            documents += 1
        elif isinstance(event, yaml.CollectionEndEvent):
            open_nodes.pop()
        elif isinstance(event, yaml.NodeEvent):
            is_key = bool(open_nodes) and open_nodes[-1] is True
            scalar = isinstance(event, yaml.ScalarEvent)
            value: Any = getattr(event, "value", None)
            quoted = scalar and bool(getattr(event, "style", None))
            if event.anchor is not None or getattr(event, "tag", None) is not None:
                clear = False
            if not open_nodes and not isinstance(event, yaml.MappingStartEvent):
                clear = False
            if (is_key and not scalar) or (scalar and not quoted and _may_fail(value)):
                clear = False
            if len(open_nodes) == 1:
                if is_key:
                    wanted = value if scalar and value in names else None
                elif wanted is not None:
                    if quoted:  # so it is text for the loader too
                        found[wanted] = value
                    else:
                        clear = False
            if open_nodes and open_nodes[-1] is not None:
                open_nodes[-1] = not is_key
            if isinstance(event, yaml.CollectionStartEvent):
                open_nodes.append(True if isinstance(event, yaml.MappingStartEvent) else None)
                clear = clear and len(open_nodes) < MAX_DEPTH
    return found if clear and documents == 1 else None
