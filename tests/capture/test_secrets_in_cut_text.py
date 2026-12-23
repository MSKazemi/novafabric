"""Text that a capsule keeps only part of is scanned before it is cut.

The capsule's secret scan runs at finalize, on what was written. A cap applied
first can take the end off a secret -- the ``@host`` of a URL password, the last
characters of a key -- so that no rule matches the part that is left.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from novafabric.adapters._capsule import begin_capture
from novafabric.capture import record

PASSWORD = "hunter" + "2sekret"
URL = f"postgresql://nova:{PASSWORD}@db.internal/app"


def _straddling(limit: int) -> str:
    """Text whose first *limit* characters end just before the URL's ``@``."""
    head = URL[: URL.index("@")]
    return "x" * (limit - len(head) - 1) + " " + URL


def _written(data_dir: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(data_dir.rglob("*")) if p.is_file())


def _retrieved_document(data_dir: Path) -> None:
    capture = begin_capture(framework="haystack", run_name="r", data_dir=data_dir)
    search = record.wrap_retriever(lambda _q: [_straddling(4096)], vector_store="v")
    search("q")
    capture.finish()  # type: ignore[union-attr]


def _google_adk_run_error(data_dir: Path) -> None:
    pytest.importorskip("google.adk")
    import asyncio

    from novafabric.adapters.google_adk import make_plugin

    plugin = make_plugin(data_dir=data_dir)
    ctx = SimpleNamespace(invocation_id="i1")

    async def _run() -> None:
        await plugin.before_run_callback(invocation_context=ctx)
        await plugin.on_run_error_callback(
            invocation_context=ctx, error=ValueError(_straddling(500))
        )

    asyncio.run(_run())


def _openai_agents_run_error(data_dir: Path) -> None:
    pytest.importorskip("agents")
    from agents.tracing.span_data import AgentSpanData
    from agents.tracing.spans import SpanError, SpanImpl
    from agents.tracing.traces import TraceImpl

    from novafabric.adapters.openai_agents import NovaCapsuleTracingProcessor

    processor = NovaCapsuleTracingProcessor(data_dir)
    trace = TraceImpl("wf", None, None, None, processor)
    trace.start()
    span = SpanImpl(trace.trace_id, None, None, processor, AgentSpanData(name="a"), None)
    span.start()
    span.set_error(SpanError(message=_straddling(500), data=None))
    span.finish()
    trace.finish()


@pytest.mark.parametrize(
    "run", [_retrieved_document, _google_adk_run_error, _openai_agents_run_error]
)
def test_a_secret_the_cap_cuts_through_is_not_stored(
    run: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")  # keeps the text at all
    run(tmp_path)
    written = _written(tmp_path)
    assert b"x" * 100 in written  # the text itself was recorded
    assert b"postgresql://nova:" in written
    assert PASSWORD[:6].encode() not in written
