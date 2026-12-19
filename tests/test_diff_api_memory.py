"""Peak memory of a shared server answering a comparison of value-dense runs (ADR-0339).

The files are inside the record and byte limits and are long arrays of empty
objects: parsed, they take over a gigabyte. The server runs in a process of its
own, so that the peak read from ``/proc`` is its alone.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import novafabric
from novafabric.serve.diff_limits import DEFAULT_MAX_DIFF_BYTES

pytest.importorskip("fastapi")
pytestmark = pytest.mark.skipif(
    not Path("/proc/self/status").exists(), reason="peak memory is read from /proc"
)

PEAK_LIMIT_KB = 512 * 1024

_SERVER = """
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from novafabric.serve.app import create_app

root = Path(sys.argv[1])
token = "test-token-1234567890abcdef"
headers = {"host": "127.0.0.1:4321", "Authorization": "Bearer " + token}
app = create_app(token=token, capsule_dir=root / "runs", db_path=root / "registry.db",
                 static_dir=None)
with TestClient(app) as client:
    answers = []
    for url in ("/api/diff?run_a=run-a&run_b=run-b", "/api/runs/run-a"):
        response = client.get(url, headers=headers)
        peak = next(line for line in Path("/proc/self/status").read_text().splitlines()
                    if line.startswith("VmHWM:"))
        answers.append([response.status_code, int(peak.split()[1]), response.text[:200]])
print(json.dumps(answers))
"""


def _write_runs(root: Path) -> int:
    """Two runs as large as the byte limit lets through; the bytes written."""
    line = '{"arguments":[' + ",".join(["{}"] * 100_000) + "]}\n"
    lines = DEFAULT_MAX_DIFF_BYTES // 2 // len(line)
    for name in ("run-a", "run-b"):
        cap = root / "runs" / name
        cap.mkdir(parents=True)
        (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
        (cap / "env.lock").write_text("")
        (cap / "model-calls.jsonl").write_text("")
        (cap / "tool-calls.jsonl").write_text(line * lines)
    return 2 * lines * len(line)


def test_a_value_dense_comparison_is_refused_within_512_mb(tmp_path: Path) -> None:
    size = _write_runs(tmp_path)
    assert 0.9 * DEFAULT_MAX_DIFF_BYTES < size <= DEFAULT_MAX_DIFF_BYTES
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA_", "NOVAFABRIC_"))}
    env |= {
        "HOME": str(tmp_path / "userhome"),
        "NOVAFABRIC_HOME": str(tmp_path / "home"),
        "PYTHONPATH": str(Path(novafabric.__file__).parents[1]),
    }
    done = subprocess.run(
        [sys.executable, "-c", _SERVER, str(tmp_path)],
        env=env, capture_output=True, text=True, timeout=240, check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    diff, detail = json.loads(done.stdout.strip().splitlines()[-1])
    for status, peak_kb, body in (diff, detail):
        assert status == 413, body
        assert "too many values" in body
        assert peak_kb <= PEAK_LIMIT_KB, f"peak {peak_kb // 1024} MB"
