"""An ADK run that ends on an error event is a failure.

A model answer can be refused or cut short without raising (a safety block, a
malformed function call): ADK yields an event with ``error_code``, calls
``after_run_callback`` as for any finished run, and nothing else says it failed.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

from novafabric.adapters.google_adk import NovaAdkPlugin


def _event(author: str, *, code: str | None = None, content: str | None = None) -> Any:
    part = SimpleNamespace(executable_code=None, code_execution_result=None)
    return SimpleNamespace(
        author=author, invocation_id="i1", error_code=code, error_message="quoted prompt",
        content=SimpleNamespace(parts=[part]) if content else None,
        actions=SimpleNamespace(transfer_to_agent=None, escalate=None),
        is_final_response=lambda: True,
    )


def _run(tmp_path: Path, events: list[Any]) -> dict[str, Any]:
    plugin = NovaAdkPlugin(tmp_path)
    # the session ADK keeps the run's events in: success is read from it
    ctx = SimpleNamespace(invocation_id="i1", session=SimpleNamespace(events=events))

    async def _main() -> None:
        await plugin.before_run_callback(invocation_context=ctx)
        for event in events:
            assert await plugin.on_event_callback(invocation_context=ctx, event=event) is None
        await plugin.after_run_callback(invocation_context=ctx)

    with (
        patch("novafabric.adapters.google_adk.capture_environment", MagicMock(return_value={})),
        patch("novafabric.capture.hooks.install_all", return_value="own:test"),
        patch("novafabric.capture.hooks.uninstall_all"),
    ):
        asyncio.run(_main())
    (path,) = tmp_path.glob("*/capsule.yaml")
    manifest: dict[str, Any] = yaml.safe_load(path.read_text())
    return manifest


@pytest.mark.parametrize(
    "events",
    [
        [_event("a", code="SAFETY")],
        # Another agent answering does not recover this one.
        [_event("a", code="SAFETY"), _event("b", content="hi")],
        # An event with neither content nor error (a state update) does not either.
        [_event("a", code="SAFETY"), _event("a")],
    ],
    ids=["error_event", "other_author_answers", "state_only_event"],
)
def test_a_run_ending_on_an_error_event_is_a_failure(
    tmp_path: Path, events: list[Any]
) -> None:
    manifest = _run(tmp_path, events)

    assert manifest["status"] == "failure"
    assert manifest["exit_code"] == 1
    assert manifest["error"]["type"] == "AdkEventError"
    assert "SAFETY" in manifest["error"]["message"]
    # The provider's text can quote the prompt: not kept at the default level.
    assert "quoted prompt" not in manifest["error"]["message"]


@pytest.mark.parametrize(
    "events",
    [
        [_event("a", content="hi")],
        # The same agent answered after the error: the run recovered.
        [_event("a", code="MALFORMED_FUNCTION_CALL"), _event("a", content="hi")],
    ],
    ids=["answer", "recovered"],
)
def test_a_run_that_answers_is_a_success(tmp_path: Path, events: list[Any]) -> None:
    manifest = _run(tmp_path, events)

    assert manifest["status"] == "success"
    assert "error" not in manifest
