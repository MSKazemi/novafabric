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
"""One nesting limit for untrusted JSON, the same on every Python version.

``RecursionError`` is not a depth limit: the depth at which the interpreter raises it
differs by an order of magnitude between Python versions. Indented output grows with
the square of the depth, so a document that is parsed and written back needs its
bound stated here.
"""

from __future__ import annotations

import json
from typing import Any, Final

#: Levels of arrays and objects a document may have, not counting anything a facet,
#: capsule or request wraps around it. Well below the roughly 990 levels Python 3.12
#: can write back indented, so a wrapped document can still be written.
MAX_JSON_NESTING: Final = 512


class NestingTooDeepError(RecursionError):
    """A document is nested past :data:`MAX_JSON_NESTING`.

    A ``RecursionError`` so that handlers for the decoder's own refusal catch it.
    """


def check_nesting(value: Any, envelope_levels: int = 0) -> None:
    """Raise :class:`NestingTooDeepError` if parsed JSON *value* is too deep.

    *envelope_levels* allows for the levels a caller wraps around the document. Such
    a caller checks the document itself once it has taken it out.
    """
    pending: list[tuple[Any, int]] = [(value, 1)]
    while pending:  # iterative: a recursive walk would hit the limit it checks
        node, depth = pending.pop()
        if isinstance(node, dict):
            children: Any = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        if depth > MAX_JSON_NESTING + envelope_levels:
            message = f"nested more than {MAX_JSON_NESTING} levels deep"
            if envelope_levels:
                message += f" (plus {envelope_levels} for what may be wrapped around it)"
            raise NestingTooDeepError(message)
        pending.extend((child, depth + 1) for child in children)


def loads_bounded(text: str, envelope_levels: int = 0) -> Any:
    """``json.loads(text)``, refusing a document :func:`check_nesting` refuses."""
    value = json.loads(text)
    check_nesting(value, envelope_levels)
    return value
