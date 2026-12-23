"""Count the values and nesting of a JSON line or YAML document before it is parsed.

Both scanners read the text only, stop at the first limit exceeded, and build none of it.
"""

from __future__ import annotations

import re
from typing import Final

import yaml

from novafabric import _bounded_yaml

#: What an opening bracket counts for in JSON, a comma or colon counting one: a
#: list or dict costs several times more to hold.
CONTAINER_UNITS: Final[int] = 2
#: How many of those units one YAML value counts as.
YAML_VALUE_WEIGHT: Final[int] = 8

#: A string, closed or not, or one structural character. A string is matched
#: whole so that nothing inside it is counted. Escaped quotes are removed first,
#: which leaves no repeated group to backtrack into.
_TOKEN = re.compile(rb'"[^"]*"?|[{}\[\],:]')
_QUOTE: Final[int] = ord('"')
_OPENERS: Final[frozenset[int]] = frozenset(b"[{")
_CLOSERS: Final[frozenset[int]] = frozenset(b"]}")


class TooManyValuesError(Exception):
    """The text holds more values than the limit."""


class TooDeepError(Exception):
    """The text nests more deeply than the limit."""


class UnbalancedError(Exception):
    """The text closes a bracket that it never opened."""


def scan_json_line(
    line: bytes, max_values: int, max_depth: int, *, refuse_unbalanced: bool = False
) -> int:
    """What the parsed size of *line* follows, from its punctuation outside strings.

    Each ``{`` and ``[`` counts :data:`CONTAINER_UNITS`, each ``,`` and ``:`` one. The
    scan itself is bounded too: closers and strings count nothing, and JSON has at most
    two tokens a unit and one, so a text with more is refused. What is returned is at
    least half the tokens, so that a total over many texts pays for scanning each.

    Raises:
        TooManyValuesError: they come to more than *max_values*.
        TooDeepError: brackets are open more than *max_depth* deep.
        UnbalancedError: with *refuse_unbalanced*, more brackets close than are open.
    """
    if b"\\" in line:
        line = line.replace(b"\\\\", b"").replace(b'\\"', b"")
    values = depth = tokens = 0
    most_tokens = 2 * max_values + 1
    for tokens, match in enumerate(_TOKEN.finditer(line), 1):
        if tokens > most_tokens:
            raise TooManyValuesError
        first = line[match.start()]
        if first == _QUOTE:
            continue
        if first in _CLOSERS:
            depth -= 1
            if depth < 0 and refuse_unbalanced:
                raise UnbalancedError
            continue
        if first in _OPENERS:
            values += CONTAINER_UNITS
            depth += 1
            if depth > max_depth:
                raise TooDeepError
        else:
            values += 1
        if values > max_values:
            raise TooManyValuesError
    return max(values, tokens // 2)


def scan_yaml(text: str, max_values: int, max_depth: int) -> int:
    """The number of values (scalars, sequences and mappings) in the YAML of *text*.

    Reads the parser's events, which build nothing.

    Raises:
        TooManyValuesError: there are more than *max_values*.
        TooDeepError: collections nest more than *max_depth* deep.
        yaml.YAMLError: the text is not valid YAML.
    """
    values = depth = 0
    for event in yaml.parse(text, Loader=_bounded_yaml.BoundedSafeLoader):
        if isinstance(event, yaml.CollectionEndEvent):
            depth -= 1
        elif isinstance(event, yaml.NodeEvent):
            values += 1
            if values > max_values:
                raise TooManyValuesError
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > max_depth:
                    raise TooDeepError
    return values
