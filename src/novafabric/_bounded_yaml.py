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

A document without aliases is limited by the depth rule only, whatever its size.
A refused document raises :class:`YamlLimitError`, a ``yaml.YAMLError``, so a
caller that refuses unreadable YAML refuses it too. The depth rule raises the
subclass :class:`YamlDepthError`, which is also a ``RecursionError``, so a caller
that already answers for over-deep nesting keeps its own message.
"""

from __future__ import annotations

import logging
from typing import IO, Any

import yaml

__all__ = [
    "MAX_ALIAS_EXPANSION",
    "MAX_DEPTH",
    "BoundedSafeLoader",
    "CapsuleManifestLoader",
    "YamlDepthError",
    "YamlLimitError",
    "safe_load",
    "safe_load_capsule",
    "top_level_texts",
]

#: Units (nodes plus scalar characters) that aliases and merge keys may add.
MAX_ALIAS_EXPANSION = 250_000

#: Levels of nesting a document may reach.
MAX_DEPTH = 100

#: Ceiling for the running size sum, so it stays a machine-sized integer.
_SIZE_CEILING = 2**62

_log = logging.getLogger(__name__)


class YamlLimitError(yaml.YAMLError):
    """A YAML document is larger or deeper than NovaFabric reads."""


class YamlDepthError(YamlLimitError, RecursionError):
    """A YAML document nests deeper than NovaFabric reads."""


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


def safe_load(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """``yaml.safe_load`` with the limits of :class:`BoundedSafeLoader`.

    Raises:
        YamlLimitError: the document exceeds a limit.
        yaml.YAMLError: the document is not valid YAML.
    """
    loader = BoundedSafeLoader(stream)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


class CapsuleManifestLoader(BoundedSafeLoader):
    """:class:`BoundedSafeLoader` that leaves timestamps and dates as their text."""


def _timestamp_as_text(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> str:
    # Built first and dropped: a value that names no instant must keep failing.
    yaml.SafeLoader.yaml_constructors["tag:yaml.org,2002:timestamp"](loader, node)
    return str(loader.construct_scalar(node))


CapsuleManifestLoader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp_as_text)


def safe_load_capsule(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """:func:`safe_load` for a capsule manifest: the same limits, dates as text."""
    loader = CapsuleManifestLoader(stream)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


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
