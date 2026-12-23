"""Cross-origin access for dashboard development, off unless asked for.

The dashboard ``nova serve`` ships is served by the server it talks to and needs no CORS.
A dashboard on another loopback port does (``npm run dev`` in ``ui/dashboard``, or one
``nova serve`` connected to another): the server it talks to is started with
:data:`DEV_CORS_ENV` on, which allows :data:`DEV_ORIGINS` and no other origin.
"""

from __future__ import annotations

import os
from typing import Final

DEV_CORS_ENV: Final = "NOVAFABRIC_SERVE_DEV_CORS"

#: Where a development dashboard listens. The topology viewer keeps the same list
#: (``packages/nova-dashboard/src/auth/serveToken.ts``); a test pins the two together.
DEV_ORIGINS: Final[tuple[str, ...]] = (
    "http://localhost:4321",
    "http://127.0.0.1:4321",
    "http://localhost:4322",
    "http://127.0.0.1:4322",
)


def dev_cors_origins() -> tuple[str, ...]:
    """The origins to allow: none, unless :data:`DEV_CORS_ENV` is on (1, true, yes, on)."""
    on = os.environ.get(DEV_CORS_ENV, "").strip().lower() in {"1", "true", "yes", "on"}
    return DEV_ORIGINS if on else ()
