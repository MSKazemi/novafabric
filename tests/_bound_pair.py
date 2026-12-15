"""An original capsule and the mocked replay capsule a replay wrote beside it (ADR-0321).

The replay capsule's ``capsule.yaml`` names the original (``replay_of_run_id``), the mode and
the digests of its evidence files, as ``write_mocked_replay_capsule`` writes them.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from _fidelity_blocks import real_faithful_block

from novafabric.capture.finalize import evidence_digests
from novafabric.replay._result import ReplayResult

ORIGINAL = "01HXBOUNDORIGINAL0000000"
REPLAY = "01HXBOUNDREPLAY000000000"


def bound_pair(tmp_path: Path) -> tuple[Path, Path]:
    original = tmp_path / "original"
    original.mkdir()
    (original / "capsule.yaml").write_text(yaml.safe_dump({"run_id": ORIGINAL, "exit_code": 0}))
    replay = tmp_path / REPLAY
    (replay / "outputs").mkdir(parents=True)
    (replay / "outputs" / "stdout.txt").write_bytes(b"answer: 42\n")
    manifest = {
        "run_id": REPLAY,
        "replay_mode": "mocked",
        "replay_of_run_id": ORIGINAL,
        "exit_code": 0,
    }
    manifest["evidence_digests"] = evidence_digests(replay)
    (replay / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return original, replay


def faithful_result(fidelity: dict | None = None) -> ReplayResult:
    return ReplayResult(
        replay_id=REPLAY,
        replay_of_run_id=ORIGINAL,
        mode="mocked",
        status="success",
        start_time="2026-12-15T00:00:00Z",
        end_time="2026-12-15T00:00:01Z",
        duration_ms=1000,
        policy_flags_used=[],
        env_warnings=[],
        fidelity=fidelity if fidelity is not None else real_faithful_block(),
    )
