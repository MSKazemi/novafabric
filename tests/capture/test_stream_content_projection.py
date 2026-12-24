"""An adapter's own stream (``a2a-tasks.jsonl``, ``bedrock-traces.jsonl``) and a content policy."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import _content_projection as projection
from novafabric.capture._content_policy import (
    LEGACY_CONTENT_POLICY,
    REASON_KEY_MISSING,
    RunContentPolicy,
    resolve_run_content_policy,
    withholds_content,
)
from novafabric.capture._content_projection import (
    CONTENT_EXT,
    REASON_PROJECTION_FAILED,
    apply_stream_content_policy,
)
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import load_or_create_digest_key

TEXT = "the user asked about order 4471"
ENTRY = {"direction": "request", "agent": "card", "input": {"text": TEXT}}


@pytest.fixture
def key_dir(tmp_path: Path) -> Path:
    load_or_create_digest_key(tmp_path / "keys")
    return tmp_path / "keys"


def _policy(directory: Path, level: str) -> RunContentPolicy:
    return resolve_run_content_policy(preview=True, level=level, key_dir=directory)


def _projected(entry: dict[str, Any], policy: RunContentPolicy) -> tuple[dict[str, Any], str | None]:
    stored, omitted = apply_stream_content_policy(entry, ("input",), policy)
    return json.loads(json.dumps(stored)), omitted


def test_without_a_policy_the_entry_is_returned_untouched() -> None:
    assert apply_stream_content_policy(ENTRY, ("input",), LEGACY_CONTENT_POLICY) == (ENTRY, None)
    assert not withholds_content(object())


@pytest.mark.parametrize("level", ["minimal", "standard", "air_gapped"])
def test_a_minimized_entry_keeps_its_structure_and_a_keyed_digest(key_dir: Path, level: str) -> None:
    policy = _policy(key_dir, level)
    stored, omitted = _projected(ENTRY, policy)
    block = stored["extensions"][CONTENT_EXT]
    assert omitted is None
    assert (stored["direction"], stored["agent"]) == ("request", "card")
    assert "input" not in stored and TEXT not in json.dumps(stored)
    assert block["content_stored"] is False and block["withheld"] == ["input"]
    assert re.fullmatch(r"[0-9A-F]{64}", block["input_digest"])
    assert block["key_id"] == policy.key_id


def test_a_full_entry_keeps_its_content_beside_the_digest(key_dir: Path) -> None:
    stored, omitted = _projected(ENTRY, _policy(key_dir, "forensic"))
    minimized, _ = _projected(ENTRY, _policy(key_dir, "standard"))
    block = stored["extensions"][CONTENT_EXT]
    assert omitted is None and stored["input"] == ENTRY["input"]
    assert block["content_stored"] is True and "withheld" not in block
    assert block["input_digest"] == minimized["extensions"][CONTENT_EXT]["input_digest"]


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_without_a_key_neither_content_nor_digest_is_stored(tmp_path: Path, level: str) -> None:
    stored, omitted = _projected(ENTRY, _policy(tmp_path / "absent", level))
    block = stored["extensions"][CONTENT_EXT]
    assert omitted == block["omitted"] == REASON_KEY_MISSING
    assert "input" not in stored and "input_digest" not in block


def test_a_projection_that_fails_omits_the_content(
    key_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_value: Any) -> str:
        raise ValueError(TEXT)

    monkeypatch.setattr(projection, "_canonical", broken)
    stored, omitted = _projected(ENTRY, _policy(key_dir, "forensic"))
    assert omitted == REASON_PROJECTION_FAILED
    assert TEXT not in json.dumps(stored) and stored["direction"] == "request"


def test_a_long_string_the_adapter_did_not_name_is_withheld_too(key_dir: Path) -> None:
    stored, _ = _projected({**ENTRY, "agent": TEXT * 20}, _policy(key_dir, "standard"))
    assert "agent" not in stored
    assert stored["extensions"][CONTENT_EXT]["withheld"] == ["agent", "input"]


def test_the_writer_projects_only_what_the_caller_calls_content(
    tmp_path: Path, key_dir: Path
) -> None:
    writer = CapsuleWriter("r1", tmp_path, content_policy=_policy(key_dir, "standard"))
    writer.open()
    writer.append_jsonl("vendor.jsonl", ENTRY, content=("input",))
    writer.append_jsonl("vendor.jsonl", {"count": 1})
    first, second = (writer.capsule_dir / "vendor.jsonl").read_text().splitlines()
    assert TEXT not in first and "input_digest" in first
    assert json.loads(second) == {"count": 1}
