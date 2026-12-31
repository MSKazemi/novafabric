"""Names what a re-run process reached that replay does not stand in for.

A replay serves recorded model and tool calls. What is listed here it neither
serves nor refuses, so the re-run reaches it, and the replay says so by name. It
is a list of known entry points, not every way out: a connection made any other
way appears, at most, by its address in the network lines.

Nothing here changes a call: the first use of each name writes one event.
"""
from __future__ import annotations

import functools
import inspect
import os
from collections.abc import Callable
from typing import Any

#: The event a re-run process writes the first time it reaches one of these.
LIVE_REACH_EVENT = "live_reach"

#: ``mcp.ClientSession`` requests other than ``tools/call``, which replay serves
#: or refuses: each of these reaches the server.
_MCP_METHODS: tuple[str, ...] = (
    "initialize", "send_ping", "set_logging_level", "list_tools", "list_resources",
    "list_resource_templates", "read_resource", "subscribe_resource",
    "unsubscribe_resource", "list_prompts", "get_prompt", "complete",
)


class _Reached:
    def __init__(self, events: Any) -> None:
        self._events = events
        self._seen: set[str] = set()

    def note(self, what: str) -> None:
        if what not in self._seen:
            self._seen.add(what)
            self._events.emit(LIVE_REACH_EVENT, what=what)

    def watch(self, owner: Any, method: str, what: Callable[[tuple[Any, ...]], str]) -> None:
        """Note ``what(args)`` whenever ``owner.method`` is called, if it exists."""
        original = getattr(owner, method, None)
        if original is None:
            return
        if inspect.iscoroutinefunction(original):

            @functools.wraps(original)
            async def noting_async(*args: Any, **kwargs: Any) -> Any:
                self.note(what(args))
                return await original(*args, **kwargs)

            setattr(owner, method, noting_async)
            return

        @functools.wraps(original)
        def noting(*args: Any, **kwargs: Any) -> Any:
            self.note(what(args))
            return original(*args, **kwargs)

        setattr(owner, method, noting)


def _named(name: str) -> Callable[[tuple[Any, ...]], str]:
    return lambda _args: name


#: (events file, name) pairs :func:`note_live_reach` has written.
_noted: set[tuple[str, str]] = set()


def note_live_reach(what: str) -> None:
    """For a wrapped client: name *what* once, in a process that a replay re-ran."""
    from novafabric.replay._contract import ReplayEventLog

    path = os.environ.get("NOVAFABRIC_REPLAY_EVENTS_PATH")
    if path and (path, what) not in _noted:
        _noted.add((path, what))
        ReplayEventLog(path).emit(LIVE_REACH_EVENT, what=what)


def observe_live_reach(events: Any) -> None:
    """In this re-run process, write an event the first time each of these is used.

    None of the SDKs is imported here: each is watched once the workload has
    imported it.
    """
    from novafabric.capture.hooks._deferred import register_post_import_hook

    reached = _Reached(events)

    def mcp_session(module: Any) -> None:
        for method in _MCP_METHODS:
            reached.watch(module.ClientSession, method, _named(f"MCP {method}"))

    def smolagents_executor(module: Any) -> None:
        # Every remote executor starts here; the code it then runs is served by the
        # recorded model replies, so it runs again in the sandbox.
        reached.watch(
            module.RemotePythonExecutor, "__init__",
            lambda args: f"smolagents remote code executor ({type(args[0]).__name__})",
        )

    def ray_task(module: Any) -> None:
        reached.watch(module.RemoteFunction, "_remote", _named("Ray task submission"))

    def ray_actor(module: Any) -> None:
        reached.watch(module.ActorClass, "_remote", _named("Ray actor creation"))
        reached.watch(module.ActorMethod, "_remote", _named("Ray actor method call"))

    def ray_job(module: Any) -> None:
        reached.watch(module.JobSubmissionClient, "submit_job", _named("Ray job submission"))

    register_post_import_hook("mcp.client.session", mcp_session)
    register_post_import_hook("smolagents.remote_executors", smolagents_executor)
    register_post_import_hook("ray.remote_function", ray_task)
    register_post_import_hook("ray.actor", ray_actor)
    register_post_import_hook("ray.dashboard.modules.job.sdk", ray_job)
