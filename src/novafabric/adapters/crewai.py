"""NovaFabric adapter for CrewAI.

Wraps a ``crewai.Crew`` object so that each ``kickoff()`` / ``kickoff_async()`` /
``akickoff()`` call, and each input of the ``*_for_each*`` fan-outs, creates a
nova run capsule.  Wire-level HTTP hooks capture every model call made
by the crew's agents automatically.

CrewAI is an **optional** dependency — this module must be importable
even when ``crewai`` is not installed.  The :func:`wrap_crew` function
will raise :class:`ImportError` at call time if the framework is missing.
"""
from __future__ import annotations

import contextvars
import functools
from pathlib import Path
from typing import Any

from novafabric.adapters._entry_points import bind_to, set_method, wrap_entry_points

#: Set while a captured call runs, so a call it makes records into its capsule.
_in_flight: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "novafabric_crewai_in_flight", default=False
)


def wrap_crew(
    crew: Any,
    *,
    run_name: str | None = None,
    data_dir: Path | None = None,
) -> Any:
    """Wrap a CrewAI ``Crew`` for NovaFabric capture.

    Patches the crew's ``kickoff``, ``kickoff_async`` and ``akickoff`` in-place
    so that each run creates a nova capsule; the original crew object is returned
    (same identity). ``copy`` is patched too: ``kickoff_for_each`` and its async
    twins run one *copy* of the crew per input, so each copy is wrapped and each
    input gets its own capsule. The wrappers forward every positional and keyword argument, and
    are set on the pydantic model without it treating them as fields
    (:mod:`novafabric.adapters._entry_points`).

    Args:
        crew: A ``crewai.Crew`` instance.
        run_name: Human-readable name stored in the capsule manifest.
            Defaults to ``"crewai-run"``.
        data_dir: Base directory for capsules.  Defaults to
            ``$NOVAFABRIC_HOME/runs`` or ``.novafabric/runs`` under CWD.

    Raises:
        ImportError: If ``crewai`` is not installed.

    Usage::

        from novafabric.adapters.crewai import wrap_crew
        crew = wrap_crew(crew, run_name="my-crew")
        result = crew.kickoff({"topic": "AI"})
    """
    try:
        import crewai  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        raise ImportError(
            "crewai is not installed. "
            "Install it with: pip install crewai"
        )

    _patch(crew, run_name or "crewai-run", data_dir)
    return crew


def _patch(crew: Any, run_name: str, data_dir: Path | None) -> None:
    def _lazy_stream(args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
        # With ``stream=True`` the kickoff only returns a stream; iterating it
        # calls the kickoff again with ``stream`` off. Capturing the first call
        # too wrote an empty "success" capsule beside the real one. A checkpoint
        # restore runs another (unwrapped) crew, so it stays captured here.
        return (
            getattr(crew, "stream", False) is True
            and kwargs.get("from_checkpoint") is None
            and len(args) < 3
        )

    wrap_entry_points(
        crew,
        ("kickoff", "kickoff_async", "akickoff"),
        framework="crewai",
        run_name=run_name,
        data_dir=data_dir,
        in_flight=_in_flight,
        bypass=_lazy_stream,
    )
    original_copy = getattr(crew, "copy", None)
    if not callable(original_copy):
        return

    def make(original: Any) -> Any:
        @functools.wraps(original)
        def copy(*args: Any, **kwargs: Any) -> Any:
            clone = original(*args, **kwargs)
            _patch(clone, run_name, data_dir)
            return clone

        return copy

    set_method(crew, "copy", bind_to(crew, original_copy, make))
