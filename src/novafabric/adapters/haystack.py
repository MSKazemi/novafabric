"""NovaFabric adapter for Haystack.

Wraps a ``haystack.Pipeline`` so that each ``run()`` writes a Run Capsule.
Wire-level hooks capture the model calls its components make.

Haystack is an **optional** dependency — this module must stay importable
without it; :func:`wrap_pipeline` raises :class:`ImportError` at call time.

Haystack 2.x's ``AsyncPipeline.run`` is a blocking convenience that drives
``run_async`` through ``asyncio.run``. Both are patched (as is
``run_async_generator``, which ``run_async`` iterates and callers may iterate
themselves), so — exactly as with
Pydantic AI's ``run_sync`` — one call would open **two** capsules and the inner
one would take the wire hooks away from the outer. A context-variable guard
makes the nested call record into the capsule that is already open.
"""
from __future__ import annotations

import contextvars
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from novafabric.adapters._capsule import begin_capture, leave, require
from novafabric.adapters._entry_points import bind_to
from novafabric.adapters._streaming import (
    Closer,
    close_when_collected,
    guard_async_iterator,
    record_outcome,
)
from novafabric.capture.hooks._lifecycle import guarded

#: Set while a capture is in flight on this task; a nested call records into it.
_in_flight: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "novafabric_haystack_in_flight", default=False
)


def wrap_pipeline(
    pipeline: Any,
    *,
    run_name: str | None = None,
    data_dir: Path | None = None,
) -> Any:
    """Wrap a Haystack ``Pipeline`` for NovaFabric capture.

    Patches ``run``, ``run_async`` and ``run_async_generator`` (whichever the
    object has) in place and returns the same object.

    Both ``Pipeline.run`` and ``AsyncPipeline.run_async`` are patched when
    present, because Haystack exposes the async variant as a separate method
    rather than as a coroutine returned by ``run``.

    Args:
        pipeline: A ``haystack.Pipeline`` (or ``AsyncPipeline``) instance.
        run_name: Name recorded in the manifest. Defaults to the class name.
        data_dir: Base directory for capsules.

    Raises:
        ImportError: If ``haystack-ai`` is not installed.

    Usage::

        from novafabric.adapters.haystack import wrap_pipeline
        pipe = wrap_pipeline(pipe, run_name="rag-qa")
        result = pipe.run({"retriever": {"query": "..."}})
    """
    require("haystack", "haystack-ai")

    resolved_name = run_name or type(pipeline).__name__ or "haystack-run"

    def _capture() -> Any:
        return begin_capture(
            framework="haystack", run_name=resolved_name, data_dir=data_dir
        )

    if hasattr(pipeline, "run"):

        def make_run(original_run: Any) -> Any:
            def wrapped_run(*args: Any, **kwargs: Any) -> Any:
                if _in_flight.get():
                    return original_run(*args, **kwargs)
                cap = _capture()
                cap.tags["entry_point"] = "run"
                token = _in_flight.set(True)
                try:
                    return original_run(*args, **kwargs)
                except BaseException as exc:
                    record_outcome(cap, exc)
                    raise
                finally:
                    leave(_in_flight, token)
                    cap.finish()

            return wrapped_run

        pipeline.run = bind_to(pipeline, pipeline.run, make_run)

    if hasattr(pipeline, "run_async"):

        def make_run_async(original_run_async: Any) -> Any:
            async def wrapped_run_async(*args: Any, **kwargs: Any) -> Any:
                if _in_flight.get():
                    return await original_run_async(*args, **kwargs)
                cap = _capture()
                cap.tags["entry_point"] = "run_async"
                token = _in_flight.set(True)
                try:
                    return await guarded(original_run_async(*args, **kwargs))
                except BaseException as exc:
                    record_outcome(cap, exc)
                    raise
                finally:
                    leave(_in_flight, token)
                    cap.finish()

            return wrapped_run_async

        pipeline.run_async = bind_to(pipeline, pipeline.run_async, make_run_async)

    if hasattr(pipeline, "run_async_generator"):

        def make_generator(original_generator: Any) -> Any:
            def wrapped_generator(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
                if _in_flight.get():
                    return original_generator(*args, **kwargs)  # type: ignore[no-any-return]
                cap = _capture()
                cap.tags["entry_point"] = "run_async_generator"
                closer = Closer(cap)
                try:
                    inner = original_generator(*args, **kwargs)
                except BaseException as exc:
                    closer.close(error=exc)
                    raise
                guarded_inner = guard_async_iterator(inner, closer, _in_flight)
                close_when_collected(guarded_inner, closer)
                return guarded_inner

            return wrapped_generator

        pipeline.run_async_generator = bind_to(
            pipeline, pipeline.run_async_generator, make_generator
        )

    return pipeline
