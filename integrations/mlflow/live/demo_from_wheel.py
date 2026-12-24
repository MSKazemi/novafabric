#!/usr/bin/env python3
"""Run ``examples/mlflow-demo`` from a built wheel, as a first-time user would.

1. Installs NovaFabric's wheel, and nothing else, in a new virtual environment, copies
   the demo out of the checkout and runs it there. The demo compares every step with
   what its README says; this script also checks that the installed package was used.
2. Runs every command of the demo's README as it is written, with a new home folder.

Prints how long each step took and the machine it ran on: one run, not a benchmark.
Exits 1 on any failure. No MLflow and no server. The network is needed for the Python
packages. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from check import REPO, build_wheel, install_wheel, new_environment

DEMO = REPO / "examples" / "mlflow-demo"
TIMEOUT_S = 1200


def readme_commands(text: str) -> list[tuple[str, int]]:
    """Each command line of the ``bash`` blocks, with the exit code the page gives (0 if none)."""
    commands = []
    for block in re.findall(r"^```bash\n(.*?)^```", text, re.MULTILINE | re.DOTALL):
        for line in block.splitlines():
            if line.strip() and not line.startswith("#"):
                code = re.search(r"# exits (\d+)", line)
                commands.append((line, int(code[1]) if code else 0))
    return commands


def machine() -> str:
    cpu = platform.machine()
    memory = ""
    if sys.platform == "linux":
        found = re.search(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(), re.M)
        cpu = found[1] if found else cpu
        size = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        memory = f", {size / 2**30:.0f} GiB memory"
    return (f"{cpu}, {os.cpu_count()} CPUs{memory}, {platform.platform()}, "
            f"Python {platform.python_version()}")


def _run(argv: list[str], home: Path, cwd: Path, wanted: int = 0) -> str:
    # Nothing of the caller's environment: no PYTHONPATH, no NovaFabric setting.
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(home)}
    done = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, check=False,
                          timeout=TIMEOUT_S)
    if done.returncode != wanted:
        raise RuntimeError(f"exit code {done.returncode}, not {wanted}:\n"
                           f"{done.stdout[-2000:]}{done.stderr[-2000:]}")
    return done.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-mlflow-demo-check",
                        help="new or empty folder outside the checkout, for everything this writes")
    parser.add_argument("--nova-wheel", help="wheel for part 1; default: built from this checkout")
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error("Python 3.12 or later is needed")
    work = args.work.resolve()
    if work.is_relative_to(REPO):
        parser.error("--work must be outside the checkout")
    if work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty; choose another --work")
    for name in ("home", "readme-home"):
        (work / name).mkdir(parents=True)

    def timed(name: str, action: Callable[[], Any]) -> Any:
        began = time.monotonic()
        value = action()
        print(f"{time.monotonic() - began:8.1f} s  {name}", flush=True)
        return value

    def run_demo() -> dict[str, Any]:
        shutil.copytree(DEMO, work / "demo", ignore=shutil.ignore_patterns("__pycache__"))
        python = str(work / "venv" / "bin" / "python")
        report: dict[str, Any] = json.loads(
            _run([python, "demo/run.py", "out"], work / "home", work))
        if report["novafabric"]["from"] != "installed":
            raise RuntimeError(f"not the installed package: {report['novafabric']}")
        return report

    print(f"Machine: {machine()}", flush=True)
    step = ""
    began = time.monotonic()
    try:
        step = "new virtual environment"
        timed(step, lambda: new_environment(work))
        wheel = args.nova_wheel
        if wheel is None:
            step = "build the wheel"
            wheel = timed(step, lambda: build_wheel(work))
        step = "install the wheel and what it needs"
        timed(step, lambda: install_wheel(work, wheel))
        step = "the demo"
        report = timed(step, run_demo)
        for name, seconds in report["seconds"].items():
            print(f"{seconds:14.1f} s  {name}")
        total = time.monotonic() - began
        print(f"{total:8.1f} s  total, NovaFabric {report['novafabric']['version']}", flush=True)

        print("The README's commands, as written:")
        commands = readme_commands((DEMO / "README.md").read_text(encoding="utf-8"))
        if not commands:
            raise RuntimeError("the README has no command")
        for command, wanted in commands:
            step = command
            timed(command, lambda command=command, wanted=wanted: _run(  # type: ignore[misc]
                ["bash", "-c", command], work / "readme-home", REPO, wanted))
    except Exception as exc:
        print(f"FAIL  {step}\n{type(exc).__name__}: {exc}\neverything is in {work}")
        return 1
    print(f"PASS: the demo from a wheel and {len(commands)} README commands; "
          f"everything is in {work}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
