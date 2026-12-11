# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The GenAI emitter reads the call streams without following a link (NF-032).

``emit_spans`` runs during capture after the post-workload sweep, and its output is
sealed into the capsule. A link planted at ``model-calls.jsonl``/``tool-calls.jsonl``
must not be followed (the file it points at would be copied into the sealed span file),
and a FIFO must not block the capture. ``capsule.yaml`` was already read this way.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from novafabric.otel.genai_emitter import emit_spans

_SECRET = "outside-the-capsule-7f3a"


def _capsule(tmp_path: Path) -> Path:
    d = tmp_path / "capsule"
    d.mkdir()
    (d / "capsule.yaml").write_text(
        yaml.dump({"run_id": "run-nofollow", "created_at": "2026-07-04T00:00:00Z"})
    )
    return d


def _outside(tmp_path: Path, record: dict[str, object]) -> Path:
    target = tmp_path / "elsewhere.jsonl"
    target.write_text(json.dumps(record) + "\n")
    return target


def _ops(spans: list[dict[str, object]]) -> list[object]:
    return [s["attributes"]["gen_ai.operation.name"] for s in spans]  # type: ignore[index]


def test_regular_streams_still_emit_spans(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "model-calls.jsonl").write_text(json.dumps({"gen_ai.request.model": "m"}) + "\n")
    (cap / "tool-calls.jsonl").write_text(json.dumps({"tool_name": "search"}) + "\n")

    spans = emit_spans(cap)

    assert _ops(spans) == ["invoke_agent", "chat", "execute_tool"]


def test_linked_tool_calls_stream_is_not_followed(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "tool-calls.jsonl").symlink_to(_outside(tmp_path, {"tool_name": _SECRET}))

    spans = emit_spans(cap)

    assert _ops(spans) == ["invoke_agent"]
    assert _SECRET not in json.dumps(spans)


def test_linked_model_calls_stream_is_not_followed(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "model-calls.jsonl").symlink_to(
        _outside(tmp_path, {"gen_ai.request.model": _SECRET})
    )

    spans = emit_spans(cap)

    assert _ops(spans) == ["invoke_agent"]
    assert _SECRET not in json.dumps(spans)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
def test_fifo_stream_reads_as_no_records_instead_of_blocking(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    os.mkfifo(cap / "model-calls.jsonl")

    spans = emit_spans(cap)

    assert _ops(spans) == ["invoke_agent"]


def test_non_object_lines_are_skipped_not_fatal(tmp_path: Path) -> None:
    # Before the fix a list/string line reached ``rec.get`` and raised, and the
    # capture's broad handler then dropped every span of the run.
    cap = _capsule(tmp_path)
    (cap / "tool-calls.jsonl").write_text(
        "\n".join(
            [
                json.dumps(["not", "a", "record"]),
                json.dumps("a string"),
                json.dumps(42),
                json.dumps({"tool_name": "kept"}),
                "{not json",
            ]
        )
        + "\n"
    )

    spans = emit_spans(cap)

    tools = [s for s in spans if s["attributes"]["gen_ai.operation.name"] == "execute_tool"]
    assert [t["attributes"]["gen_ai.tool.name"] for t in tools] == ["kept"]


def test_non_mapping_manifest_still_emits_call_spans(tmp_path: Path) -> None:
    cap = tmp_path / "dir-name-run"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.dump(["a", "list", "manifest"]))
    (cap / "tool-calls.jsonl").write_text(json.dumps({"tool_name": "search"}) + "\n")

    spans = emit_spans(cap)

    assert _ops(spans) == ["invoke_agent", "execute_tool"]
    assert spans[0]["attributes"]["gen_ai.agent.id"] == "dir-name-run"
