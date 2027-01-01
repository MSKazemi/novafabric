"""The reply behind a ``with_raw_response`` SDK call.

Such a call returns an HTTP response wrapper, so the SDK hooks have no reply to
record. The wrapper's own ``parse()`` gives it: the SDK caches the result, so the
workload gets the same object. A streamed or unread body is never touched, and
nothing here raises into the workload.
"""

from __future__ import annotations

import inspect
from typing import Any


def parse_raw_response(wrapper: Any, kwargs: dict[str, Any]) -> Any:
    """``wrapper.parse()`` when the SDK has already read the body (an awaitable on
    the Anthropic async client), else ``None``."""
    try:
        # Imported late: ``_httpx`` reaches the OpenAI hook, which imports this module.
        from novafabric.capture.hooks._httpx import _buffered_content

        if kwargs.get("stream") or _buffered_content(wrapper.http_response) is None:
            return None
        return wrapper.parse()
    except Exception:  # noqa: BLE001 -- the workload's own parse() reports it
        return None


async def parse_raw_response_async(wrapper: Any, kwargs: dict[str, Any]) -> Any:
    """:func:`parse_raw_response`, awaited where the client's ``parse()`` is async."""
    reply = parse_raw_response(wrapper, kwargs)
    if inspect.isawaitable(reply):
        try:
            return await reply
        except Exception:  # noqa: BLE001 -- the workload's own parse() reports it
            return None
    return reply
