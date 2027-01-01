"""NovaFabric adapter for AutoGen (``pyautogen`` / AG2 ``ConversableAgent``).

Wraps a ``ConversableAgent`` so that each ``initiate_chat()`` /
``a_initiate_chat()`` call creates a nova run capsule.  Wire-level HTTP hooks
capture every model call automatically.

``autogen-agentchat`` agents and teams are not supported: their ``run`` /
``run_stream`` methods are not wrapped.

AutoGen is an **optional** dependency — this module must be importable
even when ``autogen`` is not installed.  The :func:`wrap_agent` function
will raise :class:`ImportError` at call time if the framework is missing.

The module is ``autogen``, shipped by the ``autogen`` distribution.  The
``pyautogen`` distribution is now a proxy for ``autogen-agentchat``, which this
adapter does not support, and ``ag2`` 1.x ships no ``autogen`` module (package
contents read 2026-12-31).
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from novafabric.adapters._entry_points import bind_to, set_method, wrap_entry_points

#: Set while a captured call runs, so a call it makes records into its capsule.
_in_flight: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "novafabric_autogen_in_flight", default=False
)

#: Marks an executor agent this adapter has already wrapped.
_WRAPPED = "_novafabric_autogen_wrapped"


def wrap_agent(
    agent: Any,
    *,
    run_name: str | None = None,
    data_dir: Path | None = None,
) -> Any:
    """Wrap an AutoGen ``ConversableAgent`` for NovaFabric capture.

    Patches the agent's ``initiate_chat`` (and ``a_initiate_chat``) in-place so
    that each conversation creates a nova run capsule. The original agent object
    is returned (same identity) so existing references continue to work, and the
    wrappers forward every positional and keyword argument.

    ``run`` / ``run_iter`` (and their async twins) without a recipient start the
    chat from a temporary executor agent; that executor is wrapped as well.

    Args:
        agent: An ``autogen.ConversableAgent`` (or any subclass).
        run_name: Human-readable name stored in the capsule manifest.
            Defaults to the agent's ``name`` attribute, or ``"autogen-run"``.
        data_dir: Base directory for capsules.  Defaults to
            ``$NOVAFABRIC_HOME/runs`` or ``.novafabric/runs`` under CWD.

    Raises:
        ImportError: If ``autogen`` is not installed.

    Usage::

        from novafabric.adapters.autogen import wrap_agent
        agent = wrap_agent(agent, run_name="my-agent-chat")
        agent.initiate_chat(recipient, message="hello")
    """
    try:
        import autogen  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        raise ImportError(
            "the autogen module is not installed. "
            "Install it with: pip install autogen"
        )

    name = run_name or getattr(agent, "name", None) or "autogen-run"
    _patch_chat(agent, name, data_dir)
    _patch_executor_factory(agent, name, data_dir)
    return agent


def _patch_chat(agent: Any, run_name: str, data_dir: Path | None) -> None:
    wrap_entry_points(
        agent,
        ("initiate_chat", "a_initiate_chat"),
        framework="autogen",
        run_name=run_name,
        data_dir=data_dir,
        in_flight=_in_flight,
    )


def _patch_executor_factory(agent: Any, run_name: str, data_dir: Path | None) -> None:
    """Wrap the executor agent that a recipient-less ``run`` chats *from*.

    It calls ``executor.initiate_chat(agent, ...)``, so the wrapped agent's own
    methods are never reached. ``_create_or_get_executor`` is private AG2 API:
    where it is absent there is nothing to patch.
    """
    original = getattr(agent, "_create_or_get_executor", None)
    if not callable(original):
        return

    def make(create: Any) -> Any:
        @contextlib.contextmanager
        def factory(*args: Any, **kwargs: Any) -> Iterator[Any]:
            with create(*args, **kwargs) as executor:
                # The executor is cached on the agent: wrap it once, not per run.
                if not getattr(executor, "__dict__", {}).get(_WRAPPED):
                    _patch_chat(executor, run_name, data_dir)
                    object.__setattr__(executor, _WRAPPED, True)
                yield executor

        return functools.wraps(create)(factory)

    set_method(agent, "_create_or_get_executor", bind_to(agent, original, make))
