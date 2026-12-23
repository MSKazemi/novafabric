"""The exact-mode request count stops at the first call that has no seed."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags


def test_the_count_stops_at_the_first_unseeded_call(tmp_path: Path) -> None:
    capsule = tmp_path / "run"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run", "command": ["true"]}))
    calls = [{"gen_ai.request.model": "m"}, {"gen_ai.request.model": "m"}]
    (capsule / "model-calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    flags = ReplayFlags(mode="exact", output_dir=tmp_path / "out")

    result = ReplayEngine(capsule_dir=capsule, flags=flags, base_dir=tmp_path / "out").run()

    assert result.exact_eligible is False
    assert result.exact_hash_count == 1
