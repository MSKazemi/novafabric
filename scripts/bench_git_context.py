"""Measure what ``NOVAFABRIC_CAPTURE_GIT=on`` adds to the start of a workload.

``nova capture`` asks git about the working directory before it starts the command, and
waits for the answer. This script times exactly that call, ``git_context()``, in throwaway
repositories it makes itself. Prints one JSON object.

    python scripts/bench_git_context.py
    python scripts/bench_git_context.py --files 1000 --calls 50

Cases, for each number of tracked files (1 KiB each, 100 to a directory):

* ``off``: the switch is not set;
* ``clean``: nothing changed since the commit;
* ``touched``: every file has a new time but the same content, so git reads them all.

``hanging_git`` uses a stand-in git that never answers: it shows what the time limit
costs at most. Every answer is checked, and a wrong one stops the measurement.

The files were just written, so they are in the page cache. A cold disk or a network file
system is slower, and is not measured. One run describes one machine, not a guarantee.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import platform
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from novafabric.capture.git_context import GIT_CAPTURE_ENV, TIME_LIMIT_S, git_context

_OLD = 1_000_000_000  # long before the index is written, so git trusts the recorded times


def _git(repo: Path, *args: str) -> None:
    identity = ("-c", "user.name=bench", "-c", "user.email=bench@example.invalid")
    subprocess.run(
        ["git", *identity, *args], cwd=repo, check=True, capture_output=True, timeout=300
    )


def _repository(repo: Path, files: int) -> list[Path]:
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    paths = []
    for number in range(files):
        path = repo / f"d{number // 100}" / f"f{number}.txt"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"{number}\n".ljust(1024, "x"))
        os.utime(path, (_OLD, _OLD))
        paths.append(path)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "files")
    return paths


def _measure(repo: Path, calls: int, *, answer: bool) -> dict[str, float | int]:
    """Times of *calls* calls. *answer*: whether each must give a clean ``git`` object."""
    times = []
    for _ in range(calls):
        began = time.perf_counter()
        facts = git_context(repo)
        times.append((time.perf_counter() - began) * 1000)
        if (facts is not None) != answer or (facts and facts["dirty"]):
            raise SystemExit(f"unexpected answer, measurement stopped: {facts}")
    times.sort()
    return {
        "calls": calls,
        "median_ms": round(statistics.median(times), 3),
        "p95_ms": round(times[math.ceil(0.95 * calls) - 1], 3),  # nearest rank
        "max_ms": round(times[-1], 3),
    }


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--files", type=_positive, nargs="+", default=[100, 1000, 10000],
                        help="tracked files per repository (default: 100 1000 10000)")
    parser.add_argument("--calls", type=_positive, default=30,
                        help="timed calls per case (default: 30)")
    parser.add_argument("--hanging-calls", type=_positive, default=3,
                        help="timed calls with a git that never answers (default: 3)")
    args = parser.parse_args()

    logging.disable(logging.WARNING)  # the hanging case warns each time, as it should
    # Neither this shell's git variables nor the user's git settings take part.
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        del os.environ[name]
    load_before = os.getloadavg()
    cases: dict[str, dict[str, float | int]] = {}
    with tempfile.TemporaryDirectory(prefix="nova-bench-git-") as directory:
        top = Path(directory)
        os.environ["HOME"] = os.environ["XDG_CONFIG_HOME"] = directory
        for files in args.files:
            repo = top / f"repo-{files}"
            if repo.exists():
                continue
            paths = _repository(repo, files)
            os.environ.pop(GIT_CAPTURE_ENV, None)
            cases[f"off/{files}"] = _measure(repo, args.calls, answer=False)
            os.environ[GIT_CAPTURE_ENV] = "on"
            git_context(repo)  # one call that does not count
            cases[f"clean/{files}"] = _measure(repo, args.calls, answer=True)
            for path in paths:
                os.utime(path, (_OLD + 1, _OLD + 1))
            cases[f"touched/{files}"] = _measure(repo, args.calls, answer=True)
        version = subprocess.run(
            ["git", "--version"], check=True, capture_output=True, text=True, timeout=30
        ).stdout.strip()
        programs = top / "bin"
        programs.mkdir()
        fake = programs / "git"
        fake.write_text("#!/bin/sh\nexec sleep 60\n")
        fake.chmod(0o755)
        os.environ["PATH"] = f"{programs}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
        cases["hanging_git"] = _measure(repo, args.hanging_calls, answer=False)
    print(json.dumps({
        "time_limit_s": TIME_LIMIT_S,
        "git": version,
        "python": platform.python_version(),
        "system": f"{platform.system()} {platform.release()}",
        "cpus": os.cpu_count(),
        "load_average_before": [round(value, 1) for value in load_before],
        "load_average_after": [round(value, 1) for value in os.getloadavg()],
        "cases": cases,
    }, indent=2))


if __name__ == "__main__":
    main()
