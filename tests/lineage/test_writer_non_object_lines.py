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
"""A valid-JSON line that is not an object no longer loses a run's whole lineage.

``assets.jsonl`` / ``produced.jsonl`` lines were read with ``json.loads`` and
then ``.get``: a torn line was skipped, but ``null``, a string or a list raised
``AttributeError``. Capture's lineage step is best-effort, so the exception was
printed and no ``lineage.jsonl`` was written at all. A ``capsule.yaml`` whose
top level is not a mapping did the same through ``replay_of_run_id``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from novafabric.lineage._types import node_from_edge_dict
from novafabric.lineage._writer import LineageWriter

RUN = "01HXRUN000000000000002"


def _capsule(tmp_path: Path, manifest: object | None = None) -> Path:
    cap = tmp_path / RUN
    cap.mkdir()
    body = {"run_id": RUN} if manifest is None else manifest
    (cap / "capsule.yaml").write_text(yaml.safe_dump(body))
    return cap


def _infer(cap: Path) -> list:
    return LineageWriter(capsule_dir=cap, run_id=RUN).infer()


@pytest.mark.parametrize("bad", ["null", '"model-x"', "[1, 2]", "42", "true"])
def test_non_object_asset_line_is_skipped_and_the_rest_kept(tmp_path: Path, bad: str) -> None:
    cap = _capsule(tmp_path)
    (cap / "assets.jsonl").write_text(
        '{"asset_ref": "model-a@1", "registry": "local"}\n'
        f"{bad}\n"
        '{"asset_ref": "model-b@2"}\n'
    )
    consumed = [e for e in _infer(cap) if e.edge_type == "consumed"]
    assert [e.target["asset_ref"] for e in consumed] == ["model-a@1", "model-b@2"]


@pytest.mark.parametrize("bad", ["null", '"out.txt"', '["out.txt"]'])
def test_non_object_produced_line_is_skipped(tmp_path: Path, bad: str) -> None:
    cap = _capsule(tmp_path)
    (cap / "produced.jsonl").write_text(f'{bad}\n{{"path": "outputs/report.txt"}}\n')
    produced = [e for e in _infer(cap) if e.evidence_refs == ["produced.jsonl"]]
    assert [e.source["artifact_ref"]["path"] for e in produced] == ["outputs/report.txt"]


def test_non_string_fields_are_not_stringified_into_node_refs(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "assets.jsonl").write_text(
        '{"asset_ref": {"name": "m"}}\n'
        '{"asset_ref": "m@1", "registry": null}\n'
        '{"asset_ref": "m@1", "registry": 7}\n'
        '{"asset_ref": "ok@1", "registry": "hf"}\n'
    )
    (cap / "produced.jsonl").write_text('{"path": 123}\n{"path": ["a"]}\n')
    edges = _infer(cap)
    consumed = [e for e in edges if e.edge_type == "consumed"]
    assert [(e.target["registry"], e.target["asset_ref"]) for e in consumed] == [("hf", "ok@1")]
    assert node_from_edge_dict(consumed[0].target).ref == "hf:ok@1"
    assert not [e for e in edges if e.evidence_refs == ["produced.jsonl"]]


@pytest.mark.parametrize("manifest", [["a", "list"], "a scalar"])
def test_non_mapping_manifest_yields_no_replay_edge_and_no_crash(
    tmp_path: Path, manifest: object
) -> None:
    cap = _capsule(tmp_path, manifest)
    (cap / "assets.jsonl").write_text('{"asset_ref": "model-a@1"}\n')
    edges = _infer(cap)
    assert not [e for e in edges if e.edge_type == "replayed_from"]
    assert [e.edge_type for e in edges] == ["consumed"]


def test_replay_of_run_id_still_emits_its_edge(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, {"run_id": RUN, "replay_of_run_id": "01HXORIG00000000000000001"})
    [edge] = [e for e in _infer(cap) if e.edge_type == "replayed_from"]
    assert edge.target == {"kind": "run", "run_id": "01HXORIG00000000000000001"}


def test_non_string_replay_of_run_id_is_ignored(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, {"run_id": RUN, "replay_of_run_id": 12345})
    assert not [e for e in _infer(cap) if e.edge_type == "replayed_from"]


def test_write_succeeds_after_a_non_object_line(tmp_path: Path) -> None:
    """End to end: infer + write produce lineage.jsonl despite the bad line."""
    cap = _capsule(tmp_path)
    (cap / "assets.jsonl").write_text('null\n{"asset_ref": "model-a@1"}\n')
    writer = LineageWriter(capsule_dir=cap, run_id=RUN)
    path = writer.write(writer.infer())
    lines = path.read_text().splitlines()
    assert len(lines) == 1
    assert '"model-a@1"' in lines[0]
