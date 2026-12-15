"""An original capsule and the replay capsule a re-executing replay wrote beside it.

The shape ADR-0321 gives a replay capsule: its own ``run_id``, ``replay_of_run_id``
naming the original, a ``replay_mode`` and the replayed streams under ``outputs/``.
``BIT_EXACT`` is signed only when the signer derives its digest pair from such a pair.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

ORIGINAL_RUN_ID = "01HXMEASUREDORIGINAL000000"


def _capsule(root: Path, manifest: dict[str, object], stdout: bytes | None, stderr: bytes | None) -> Path:
    root.mkdir(parents=True)
    (root / "capsule.yaml").write_text(yaml.dump(manifest))
    for name, data in (("stdout.txt", stdout), ("stderr.txt", stderr)):
        if data is not None:
            (root / "outputs").mkdir(exist_ok=True)
            (root / "outputs" / name).write_bytes(data)
    return root


def capsule_pair(
    tmp_path: Path,
    *,
    replay_stdout: bytes | None = b"answer: 42\n",
    original_stdout: bytes | None = b"answer: 42\n",
    replay_exit: int = 0,
    replay_of: str = ORIGINAL_RUN_ID,
    replay_mode: str = "exact",
) -> tuple[Path, Path]:
    original = _capsule(
        tmp_path / "original",
        {"run_id": ORIGINAL_RUN_ID, "exit_code": 0, "capture_mode": "cli-wrapper"},
        original_stdout,
        None,
    )
    replay = _capsule(
        tmp_path / "replay",
        {
            "run_id": "01HXMEASUREDREPLAY0000000",
            "replay_of_run_id": replay_of,
            "replay_mode": replay_mode,
            "exit_code": replay_exit,
        },
        replay_stdout,
        None,
    )
    return original, replay


def capsule_hash(original: Path) -> str:
    return "sha256:" + hashlib.sha256((original / "capsule.yaml").read_bytes()).hexdigest()
