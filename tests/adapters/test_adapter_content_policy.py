"""A2A, Bedrock AgentCore and run-level error messages under a run's content policy.

Only a full policy with a usable key (``forensic``) stores their content. Every other one
leaves a keyed digest or none, never an unkeyed one, and says the content was withheld.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from adapters.test_bedrock_agentcore_capture import _PROMPT, _events, _invoke
from adapters.test_capture_error_message_level import PATHS, TEXT
from novafabric.capture._content_policy import resolve_run_content_policy
from novafabric.capture._content_projection import CONTENT_EXT, WITHHELD_TEXT
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import load_or_create_digest_key

#: (level, the installation has a key, the policy stores content)
CASES = [
    ("minimal", True, False),
    ("standard", True, False),
    ("air_gapped", True, False),
    ("forensic", True, True),
    ("forensic", False, False),
    ("standard", False, False),
]


@pytest.fixture(params=CASES, ids=lambda case: f"{case[0]}-{'key' if case[1] else 'no-key'}")
def case(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, bool, bool]:
    """Give every writer the policy of one case."""
    level, has_key, stored = request.param
    keys = tmp_path / "keys"
    if has_key:
        load_or_create_digest_key(keys)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    policy = resolve_run_content_policy(preview=True, level=level, key_dir=keys)
    monkeypatch.setattr(CapsuleWriter, "content_policy", property(lambda _self: policy))
    return level, has_key, stored


def _holds(directory: Path, text: str) -> bool:
    forms = (text.encode(), hashlib.sha256(text.encode()).hexdigest().encode())
    return any(
        form in path.read_bytes() for path in directory.rglob("*") if path.is_file()
        for form in forms
    )


def _check(entry: dict[str, Any], field: str, case: tuple[str, bool, bool]) -> None:
    _level, has_key, stored = case
    block = entry["extensions"][CONTENT_EXT]
    assert (field in entry) is stored
    assert block["content_stored"] is stored
    assert (f"{field}_digest" in block) is has_key
    assert ("omitted" in block) is not has_key
    assert not [name for name in entry if name.endswith("digest")]  # none unkeyed


def test_the_a2a_task_stream(tmp_path: Path, case: tuple[str, bool, bool]) -> None:
    pytest.importorskip("a2a")
    from adapters.test_a2a_call_lifecycle import _CANARY, _REPLY, _TEXT, _exchange

    runs = tmp_path / "runs"
    request, response = _exchange(runs, _TEXT, _REPLY)
    _check(request, "input", case)
    _check(response, "result", case)
    assert response.get("state") == (None if case[2] else "TASK_STATE_COMPLETED")
    assert _holds(runs, _CANARY) is case[2]


def test_the_agentcore_trace_stream(tmp_path: Path, case: tuple[str, bool, bool]) -> None:
    runs = tmp_path / "runs"
    list(_invoke(runs, iter(_events()))["completion"])
    (log,) = runs.glob("*/bedrock-traces.jsonl")
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [e["trace_type"] for e in entries] == ["orchestrationTrace", "guardrailTrace"]
    for entry in entries:
        assert entry["agent_id"] == "AGENT1" and entry["event_time"]
        _check(entry, entry["trace_type"], case)
    assert _holds(runs, _PROMPT) is case[2]


@pytest.mark.parametrize("path", PATHS)
def test_the_runs_error_message(tmp_path: Path, path: str, case: tuple[str, bool, bool]) -> None:
    runs = tmp_path / "runs"
    fail, error_type = PATHS[path]
    fail(runs)
    (manifest,) = runs.glob("*/capsule.yaml")
    error = yaml.safe_load(manifest.read_text())["error"]
    assert error["type"] == error_type
    assert error["message"] == (TEXT if case[2] else WITHHELD_TEXT)
    assert _holds(runs, TEXT) is case[2]
