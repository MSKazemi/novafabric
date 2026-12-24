"""Values and names a program or a server chose do not pass a content policy's allow-list."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._content_policy import RunContentPolicy, resolve_run_content_policy
from novafabric.capture._content_projection import CONTENT_EXT, apply_content_policy
from novafabric.capture._tool_content_projection import apply_tool_content_policy
from novafabric.capture.content_digest import load_or_create_digest_key
from novafabric.replay._servability import is_metadata_call

TEXT = "ZQ-4471"


@pytest.fixture
def policy(tmp_path: Path) -> RunContentPolicy:
    load_or_create_digest_key(tmp_path)
    return resolve_run_content_policy(preview=True, level="standard", key_dir=tmp_path)


def _model(policy: RunContentPolicy, **fields: Any) -> dict[str, Any]:
    stored, omitted = apply_content_policy({"gen_ai.system": "openai", **fields}, policy)
    assert omitted is None and TEXT not in json.dumps(stored)
    return stored


def _tool(policy: RunContentPolicy, **fields: Any) -> dict[str, Any]:
    stored, omitted = apply_tool_content_policy({"tool_name": "t", **fields}, policy)
    assert omitted is None and TEXT not in json.dumps(stored)
    return stored


def _withheld(record: dict[str, Any]) -> list[str]:
    names = record["extensions"][CONTENT_EXT]["withheld"]
    assert isinstance(names, list)
    return names


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://h.test/v1/chat/completions", "https://h.test/v1/chat/completions"),
        (f"https://h.test/generate/{TEXT}?q={TEXT}#{TEXT}", "https://h.test/generate/(withheld)"),
        (f"https://h.test/v1beta/models/{TEXT}:streamGenerateContent",
         "https://h.test/v1beta/models/(withheld):streamGenerateContent"),
        (f"http://u:{TEXT}@[::1]:11434/api/tags", "http://[::1]:11434/api/tags"),
        (f"https://h.test:{TEXT}/v1", None),
    ],
)
def test_an_endpoint_keeps_only_a_known_route(
    policy: RunContentPolicy, url: str, kept: str | None
) -> None:
    stored = _model(policy, endpoint=url)
    assert stored.get("endpoint") == kept
    assert ("endpoint" in _withheld(stored)) is (kept != url)


@pytest.mark.parametrize(
    ("system", "url", "metadata"),
    [
        ("ollama", "http://h.test/api/tags", True),
        ("ollama", "http://h.test/api/chat", False),
        ("aws.bedrock", f"https://h.test/model/{TEXT}/converse", False),
        ("aws.bedrock", f"https://h.test/foundation-models/{TEXT}", True),
    ],
)
def test_replay_still_tells_a_metadata_call_apart(
    policy: RunContentPolicy, system: str, url: str, metadata: bool
) -> None:
    stored = _model(policy, **{"gen_ai.system": system, "endpoint": url})
    assert is_metadata_call(stored) is metadata


@pytest.mark.parametrize("project", [_model, _tool])
@pytest.mark.parametrize(
    ("kind", "kept"),
    [("RateLimitError", "RateLimitError"), ("context_length_exceeded", "context_length_exceeded"),
     (f"no such order {TEXT}", "Error")],
)
def test_an_error_type_is_an_identifier(
    policy: RunContentPolicy, project: Any, kind: str, kept: str
) -> None:
    stored = project(policy, status="error", error={"type": kind, "message": TEXT})
    assert stored["error"]["type"] == kept


@pytest.mark.parametrize("project", [_model, _tool])
def test_a_name_that_is_not_ours_is_not_listed(policy: RunContentPolicy, project: Any) -> None:
    stored = project(policy, **{
        f"order {TEXT}": 1, "extensions": {TEXT: 1, "io.novafabric.sdk_error": {"a": TEXT}},
    })
    assert {"(other)", "extensions.(other)", "extensions.io.novafabric.sdk_error"} <= set(
        _withheld(stored)
    )
    # The digest still covers the names.
    other = project(policy, **{
        f"order {TEXT} b": 1, "extensions": {TEXT: 1, "io.novafabric.sdk_error": {"a": TEXT}},
    })
    first, second = (r["extensions"][CONTENT_EXT]["withheld_digest"] for r in (stored, other))
    assert first != second


def test_usage_keeps_the_counts_the_schema_defines(policy: RunContentPolicy) -> None:
    usage = {"input_tokens": 3, "extra": {"audio_seconds": 2}}
    stored = _model(policy, **{"nova.usage": usage})
    assert stored["nova.usage"] == usage and "nova.usage" not in _withheld(stored)
    stored = _model(policy, **{"nova.usage": {
        **usage, TEXT: 1, "raw_ref": TEXT, "extra": {"audio_seconds": 2, f"order {TEXT}": 1},
    }})
    assert stored["nova.usage"] == usage and "nova.usage" in _withheld(stored)


@pytest.mark.parametrize(
    ("provider", "kept"),
    [
        ("python://My.Module", "python://My.Module"),
        ("mcp://@scope/Server", "mcp://@scope/Server"),
        ("temporal", "temporal"),
        (f"https://u:{TEXT}@h.test/tools/{TEXT}?key={TEXT}", "https://h.test/tools/(withheld)"),
        (f"file:///srv/{TEXT}", "(withheld)"),
    ],
)
def test_a_tool_provider_that_is_an_address_is_reduced(
    policy: RunContentPolicy, provider: str, kept: str
) -> None:
    stored = _tool(policy, tool_provider=provider)
    assert stored["tool_provider"] == kept
    assert ("tool_provider" in _withheld(stored)) is (kept != provider)
