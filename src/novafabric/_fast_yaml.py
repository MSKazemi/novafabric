"""``yaml.dump(value, allow_unicode=True)``, written by libyaml where that gives the same bytes.

A capsule writes its manifest several times (scanned, redacted, checked, written), and
PyYAML's own emitter took about a sixth of the CPU time of one OTLP trace request.
PyYAML's libyaml binding is several times faster, but writes some values in another form
(characters outside the basic plane as escapes; an empty or a long key without ``?``).
So it is used only for a value made of what both write alike, checked first; every other
value, and an install without the binding, goes through PyYAML's emitter as before. The
bytes are therefore the same either way: digests, seals and redaction offsets do not move.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

_PRINTABLE_ASCII = re.compile(r"[ -~]*")
#: PyYAML writes a key of 128 characters or more, quotes included, on a line of its own;
#: libyaml counts them another way.
_MAX_KEY = 60
#: Containers deeper than this are left to PyYAML, which says what is wrong with them.
_MAX_DEPTH = 50


def _written_alike(value: Any) -> bool:
    """Whether both emitters write *value* the same way."""
    seen: set[int] = set()  # a container met twice is written as an anchor and an alias

    def check(item: Any, depth: int) -> bool:
        kind = type(item)
        if kind is str:
            return _PRINTABLE_ASCII.fullmatch(item) is not None
        if item is None or kind is bool or kind is int or kind is float:
            return True
        if kind is not dict and kind is not list or depth > _MAX_DEPTH or id(item) in seen:
            return False
        seen.add(id(item))
        if kind is list:
            return all(check(entry, depth + 1) for entry in item)
        return all(
            type(key) is str
            and 0 < len(key) <= _MAX_KEY
            and check(key, depth)
            and check(entry, depth + 1)
            for key, entry in item.items()
        )

    # A scalar on its own is a document that the two end differently.
    return type(value) is dict and check(value, 0)


def dump(value: Any) -> str:
    """The text ``yaml.dump(value, allow_unicode=True)`` returns."""
    if yaml.__with_libyaml__ and _written_alike(value):
        return str(yaml.dump(value, allow_unicode=True, Dumper=yaml.CDumper))
    return str(yaml.dump(value, allow_unicode=True))
