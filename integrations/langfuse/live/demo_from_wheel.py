#!/usr/bin/env python3
"""Run ``examples/langfuse-demo`` from a built wheel, as a first-time user would.

1. Installs NovaFabric's wheel, and nothing else, in a new virtual environment, copies
   the demo out of the checkout and runs it there. This script checks that the installed
   package was used.
2. Where the machine allows it, that run has no network at all: it is in a network
   namespace of its own (``unshare``) with only the loopback interface. Where not, it
   says ``NOT CHECKED``; ``--require-isolation`` makes that a failure.
3. Runs every command of the demo's README as it is written, with a new home folder.

Prints ``PASS`` or ``FAIL`` per check and exits 1 on any ``FAIL``. No Langfuse, no key and
no Docker. The network is needed for the Python packages. Standard library only.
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

REPO = Path(__file__).resolve().parents[3]
DEMO = REPO / "examples" / "langfuse-demo"
TIMEOUT_S = 1200
# A user and a network namespace of its own, with the loopback interface up.
ISOLATED = ["unshare", "--user", "--map-root-user", "--net", "sh", "-c",
            'ip link set lo up && exec "$@"', "sh"]  # fmt: skip
# Exits 0 only if loopback works and there is no other interface.
PROBE = """
import socket
server = socket.create_server(("127.0.0.1", 0))
socket.create_connection(server.getsockname(), timeout=5).close()
raise SystemExit([name for _, name in socket.if_nameindex()] != ["lo"])
"""


def readme_commands(text: str) -> list[tuple[str, int]]:
    """Each command line of the ``bash`` blocks, with the exit code the page gives (0 if none)."""
    commands = []
    for block in re.findall(r"^```bash\n(.*?)^```", text, re.MULTILINE | re.DOTALL):
        for line in block.splitlines():
            if line.strip() and not line.startswith("#"):
                code = re.search(r"# exits (\d+)", line)
                commands.append((line, int(code[1]) if code else 0))
    return commands


def can_isolate() -> bool:
    try:
        done = subprocess.run(
            [*ISOLATED, sys.executable, "-c", PROBE], capture_output=True, check=False, timeout=60)
    except OSError:
        return False
    return done.returncode == 0


def _run(argv: list[str], home: Path, cwd: Path, wanted: int = 0) -> str:
    # Nothing of the caller's environment: no PYTHONPATH, no NovaFabric or Langfuse setting.
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(home)}
    done = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, check=False,
                          timeout=TIMEOUT_S)
    if done.returncode != wanted:
        raise RuntimeError(f"exit code {done.returncode}, not {wanted}:\n"
                           f"{done.stdout[-4000:]}{done.stderr[-2000:]}")
    return done.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-langfuse-demo-check",
                        help="new or empty folder outside the checkout, for everything this writes")
    parser.add_argument("--nova-wheel", help="wheel for part 1; default: built from this checkout")
    parser.add_argument("--require-isolation", action="store_true",
                        help="fail when the demo cannot be run without a network")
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
    python = str(work / "venv" / "bin" / "python")

    def install() -> None:
        _run([sys.executable, "-m", "venv", str(work / "venv")], work / "home", work)
        wheel = args.nova_wheel and str(Path(args.nova_wheel).resolve())
        if not wheel:
            _run([python, "-m", "pip", "wheel", "--quiet", "--no-deps",
                  "--wheel-dir", str(work / "dist"), str(REPO)], work / "home", work)
            (built,) = (work / "dist").glob("novafabric-*.whl")
            wheel = str(built)
        _run([python, "-m", "pip", "install", "--quiet", wheel], work / "home", work)

    isolated = can_isolate()

    def demo() -> None:
        shutil.copytree(DEMO, work / "demo", ignore=shutil.ignore_patterns("__pycache__"))
        command = [python, "demo/run.py", "out"]
        print(_run([*ISOLATED, *command] if isolated else command, work / "home", work), end="")
        report = json.loads((work / "out" / "report.json").read_text(encoding="utf-8"))
        if report["novafabric"]["from"] != "installed":
            raise RuntimeError(f"not the installed package: {report['novafabric']}")

    steps: list[tuple[str, Callable[[], object]]] = [
        ("wheel: it is built and installed, with only what it needs, in a new environment",
         install),
        ("demo: it passes from the installed package, outside the checkout", demo),
    ]
    page = readme_commands((DEMO / "README.md").read_text(encoding="utf-8"))
    for command, wanted in page:
        steps.append((
            f"README: {command}",
            lambda command=command, wanted=wanted: _run(  # type: ignore[misc]
                ["bash", "-c", command], work / "readme-home", REPO, wanted)))

    print(f"Machine: {platform.platform()}, {os.cpu_count()} CPUs, "
          f"Python {platform.python_version()}", flush=True)
    for text, action in steps:
        began = time.monotonic()
        try:
            action()
        except Exception as exc:
            # Each step needs the one before it.
            print(f"FAIL  {text}\n{type(exc).__name__}: {exc}\neverything is in {work}")
            return 1
        print(f"PASS  {text}  ({time.monotonic() - began:.1f} s)", flush=True)
    if isolated:
        print("PASS  no-network: the demo ran with the loopback interface only")
    else:
        print(f"{'FAIL' if args.require_isolation else 'NOT CHECKED'}  no-network: this machine "
              "does not let the script make a network namespace (unshare, ip)")
    print(f"everything is in {work}")
    return 1 if args.require_isolation and not isolated else 0


if __name__ == "__main__":
    sys.exit(main())
