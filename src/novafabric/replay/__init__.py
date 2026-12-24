from __future__ import annotations

from typing import TYPE_CHECKING, Any

from novafabric.replay._flags import ReplayFlags

if TYPE_CHECKING:
    from novafabric.replay._engine import ReplayEngine

__all__ = ["ReplayEngine", "ReplayFlags"]


def __getattr__(name: str) -> Any:
    # On first use: a capture imports this package for the replayability summary only,
    # and the engine brings the dispatcher, asyncio and every hook's replay side.
    if name == "ReplayEngine":
        from novafabric.replay._engine import ReplayEngine

        globals()[name] = ReplayEngine
        return ReplayEngine
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
