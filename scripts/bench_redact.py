"""Measure ``nova redact`` on runs that are nearly all tiny JSON values.

    python scripts/bench_redact.py --mb 2 8
    python scripts/bench_redact.py --mb 2 8 --shape secrets
    python scripts/bench_redact.py --mb 32 --time-limit 1

Prints one JSON object per shape and size: the seconds of CPU and of wall time one
``nova redact`` took, without the start of the process. The two times of one shape show
whether the cost follows the size of the run. With ``--time-limit``, ``stopped`` says
whether that limit ended it, and ``wall_s`` then how far past the limit it ran. Shapes:

- ``objects``: one record of ``{}``, three bytes a value;
- ``numbers``: one record of small named numbers;
- ``secrets``: a made-up key in every short record, so a finding every 30 bytes;
- ``signed``: model calls of one short signed ``thinking`` block each.

Nothing here reads or writes a NovaFabric home: everything, the audit log included, stays
in a temporary directory, which is removed at the end.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import string
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

_RNG = random.Random(983)


def _letters(count: int, alphabet: str = string.ascii_letters + string.digits) -> str:
    return "".join(_RNG.choices(alphabet, k=count))


def _objects(size: int) -> str:
    return '{"v":[' + ",".join(["{}"] * (size // 3)) + "]}\n"


def _numbers(size: int) -> str:
    return '{"v":{' + ",".join(f'"k{i:06}":{i % 10}' for i in range(size // 12)) + "}}\n"


def _secrets(size: int) -> str:
    keys = string.ascii_uppercase + "234567"
    return "".join(f'{{"k":"{"AK" + "IA"}{_letters(16, keys)}"}}\n' for _ in range(size // 29))


def _signed(size: int) -> str:
    lines = []
    while size > 0:
        # 40 letters and digits between slashes: only a shape-only rule matches it.
        signature = f"/{_letters(40)}/{len(lines):x}/"
        block = {"type": "thinking", "thinking": "", "signature": signature}
        record = {"gen_ai.request.messages": [{"role": "assistant", "content": [block]}]}
        lines.append(json.dumps(record, separators=(",", ":")) + "\n")
        size -= len(lines[-1])
    return "".join(lines)


SHAPES: dict[str, tuple[str, Callable[[int], str]]] = {
    "objects": ("trace.jsonl", _objects),
    "numbers": ("trace.jsonl", _numbers),
    "secrets": ("trace.jsonl", _secrets),
    "signed": ("model-calls.jsonl", _signed),
}


def measure(
    shape: str, size: int, work: Path, time_limit: int | None = None
) -> dict[str, object]:
    """One ``nova redact`` of a new run of about *size* bytes, in this process."""
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    name, build = SHAPES[shape]
    capsule = Path(tempfile.mkdtemp(dir=work)) / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-1\n")
    (capsule / name).write_text(build(size))
    written = (capsule / name).stat().st_size
    wall, cpu = time.monotonic(), time.process_time()
    limit = [] if time_limit is None else ["--time-limit", str(time_limit)]
    result = CliRunner().invoke(app, ["redact", str(capsule), *limit])
    cpu, wall = time.process_time() - cpu, time.monotonic() - wall
    stopped = result.exit_code == 2 and "time limit" in result.output
    if result.exit_code != 0 and not stopped:
        raise SystemExit(f"nova redact exited {result.exit_code}: {result.output}")
    findings = None
    if not stopped:
        proof = json.loads((capsule / "redaction-proof.json").read_text())
        findings = proof["findings_count"]["total"]
    return {
        "shape": shape,
        "mb": round(written / 1e6, 2),
        "findings": findings,
        "cpu_s": round(cpu, 2),
        "wall_s": round(wall, 2),
        **({} if time_limit is None else {"limit_s": time_limit, "stopped": stopped}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mb", type=float, nargs="+", default=[2.0, 8.0], help="run sizes")
    parser.add_argument("--shape", choices=SHAPES, nargs="+", default=list(SHAPES))
    parser.add_argument("--time-limit", type=int, help="passed to nova redact, in seconds")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nova-bench-redact-") as tmp:
        for name in [n for n in os.environ if n.startswith("NOVAFABRIC_")]:
            del os.environ[name]
        os.environ["NOVAFABRIC_HOME"] = str(Path(tmp) / "home")
        for shape in args.shape:
            measure(shape, 1000, Path(tmp))  # imports and patterns, not counted
            for mb in args.mb:
                row = measure(shape, int(mb * 1e6), Path(tmp), args.time_limit)
                print(json.dumps(row), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
