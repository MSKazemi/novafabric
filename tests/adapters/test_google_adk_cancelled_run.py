"""An ADK run cancelled from outside still gets its capsule and frees the hooks.

ADK calls neither ``after_run_callback`` nor ``on_run_error_callback`` when the
task running an invocation is cancelled (a timeout, a dropped request).
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

pytest.importorskip("google.adk.runners")

from google.adk.agents import BaseAgent  # noqa: E402
from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions import InMemorySessionService  # noqa: E402
from google.genai import types  # noqa: E402

from novafabric.adapters.google_adk import make_plugin  # noqa: E402


class _Hanging(BaseAgent):
    async def _run_async_impl(self, ctx: Any) -> AsyncGenerator[Any, None]:
        await asyncio.sleep(60)
        yield  # pragma: no cover


@pytest.mark.parametrize(
    ("inline", "reason"),
    # A timeout inside the consuming task leaves no trace of the cancellation on
    # the task once it ends, so only "no final response" can be said.
    [(False, "cancelled"), (True, "no_final_response")],
    ids=["task_cancelled", "timeout_in_task"],
)
def test_a_cancelled_invocation_is_a_partial_capsule(
    tmp_path: Path, inline: bool, reason: str
) -> None:
    released: list[str] = []

    async def _main() -> None:
        sessions = InMemorySessionService()
        session = await sessions.create_session(app_name="app", user_id="u")
        runner = Runner(
            agent=_Hanging(name="a"),
            app_name="app",
            session_service=sessions,
            plugins=[make_plugin(data_dir=tmp_path)],
        )

        async def _consume() -> None:
            async for _ in runner.run_async(
                user_id="u",
                session_id=session.id,
                new_message=types.Content(role="user", parts=[types.Part(text="hi")]),
            ):
                pass  # pragma: no cover

        if inline:  # the cancelled task itself carries on and ends normally
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(_consume(), 0.2)
        else:
            consumer = asyncio.create_task(_consume())
            await asyncio.sleep(0.2)
            consumer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await consumer

    with (
        patch("novafabric.adapters.google_adk.capture_environment", MagicMock(return_value={})),
        patch("novafabric.capture.hooks.install_all", return_value="own:test"),
        patch("novafabric.capture.hooks.uninstall_all", side_effect=released.append),
    ):
        asyncio.run(_main())

    (path,) = tmp_path.glob("*/capsule.yaml")
    manifest = yaml.safe_load(path.read_text())
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["partial_reason"] == reason
    assert released == ["own:test"]
