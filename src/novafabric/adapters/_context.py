"""Context-variable helpers shared by the adapters.

Kept out of ``adapters/_capsule.py`` so that an adapter that keeps its own capsule body can
use them without being counted as one that has moved onto the shared capsule core
(``tests/adapters/test_capsule_core_adoption.py`` classifies adapters by that import).
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import Any


def leave(flag: contextvars.ContextVar[Any], token: contextvars.Token[Any]) -> None:
    """Reset *flag* on the way out of a framework call, without ever raising.

    A coroutine the collector closes is in a context other than the one that set the
    flag, where a reset raises ``ValueError`` and would skip the ``finish()`` after it.
    """
    with contextlib.suppress(ValueError):
        flag.reset(token)
