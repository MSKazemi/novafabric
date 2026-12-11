"""A run that was cancelled or interrupted is not recorded as ``success``."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from adapters.test_new_framework_adapters import (
    _fake,
    _no_hooks,
    _quiet_capsule,
    _sole_manifest,
)

_CASES = [
    ("haystack", "wrap_pipeline", "haystack", "run"),
    ("llamaindex", "wrap_engine", "llama_index.core", "query"),
    ("pydantic_ai", "wrap_agent", "pydantic_ai", "run_sync"),
]


@pytest.mark.parametrize(("module", "func", "dep", "method"), _CASES)
def test_a_keyboard_interrupt_is_partial(
    tmp_path: Path, module: str, func: str, dep: str, method: str
) -> None:
    class _Target:
        pass

    def _interrupted(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    target = _Target()
    setattr(target, method, _interrupted)

    with _fake(dep), _no_hooks(), _quiet_capsule():
        import importlib

        wrap = getattr(importlib.import_module(f"novafabric.adapters.{module}"), func)
        wrap(target, data_dir=tmp_path)
        with pytest.raises(KeyboardInterrupt):
            getattr(target, method)("q")

    manifest = _sole_manifest(tmp_path)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "abandoned"


def test_a_cancelled_haystack_run_async_is_partial(tmp_path: Path) -> None:
    class _Pipeline:
        async def run_async(self, data: Any) -> Any:
            await asyncio.sleep(60)

    async def _main() -> None:
        await asyncio.wait_for(pipeline.run_async({}), timeout=0.01)

    with _fake("haystack"), _no_hooks(), _quiet_capsule():
        from novafabric.adapters.haystack import wrap_pipeline

        pipeline = wrap_pipeline(_Pipeline(), data_dir=tmp_path)
        with pytest.raises(TimeoutError):
            asyncio.run(_main())

    manifest = _sole_manifest(tmp_path)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == "cancelled"
