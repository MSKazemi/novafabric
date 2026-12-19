"""Every compliance and CLI module imports with no novafabric module loaded before it.

A circular import shows only when a module of the cycle is imported first, and a test
process has usually imported some other module of it already. One clean interpreter
loads the third-party libraries, then forks once per module, so each import starts from
a parent that never imported novafabric.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import novafabric

_SWEEP = r"""
import importlib, importlib.util, os, pathlib, sys, tempfile

# Shared by the forks, to keep the sweep fast. None of them is novafabric.
import click, pydantic, rich.console, typer, yaml
import cryptography.hazmat.primitives.asymmetric.ed25519
import cryptography.x509

root = pathlib.Path(importlib.util.find_spec("novafabric").origin).parent
names = []
for top in ("compliance", "cli"):
    for path in sorted((root / top).rglob("*.py")):
        parts = list(path.relative_to(root).with_suffix("").parts)
        if parts[-1] == "__main__":
            continue
        if parts[-1] == "__init__":
            parts.pop()
        names.append(".".join(["novafabric", *parts]))
assert "novafabric" not in sys.modules, "the parent must stay clean"


def child(name, report):
    code = 1
    try:
        importlib.import_module(name)
        code = 0
    except ModuleNotFoundError as exc:
        # A missing optional dependency is not what this guards.
        if exc.name and not exc.name.startswith("novafabric"):
            code = 0
        else:
            report.write_text(f"{type(exc).__name__}: {exc}")
    except BaseException as exc:
        report.write_text(f"{type(exc).__name__}: {exc}")
    finally:
        os._exit(code)


failed, running = [], {}
width = min(4, os.cpu_count() or 1)
with tempfile.TemporaryDirectory() as raw:
    pending = list(enumerate(names))
    while pending or running:
        while pending and len(running) < width:
            number, name = pending.pop()
            report = pathlib.Path(raw) / str(number)
            pid = os.fork()
            if pid == 0:
                child(name, report)
            running[pid] = (name, report)
        pid, status = os.wait()
        name, report = running.pop(pid)
        if status:
            why = report.read_text() if report.exists() else f"exit status {status}"
            failed.append(f"{name}: {why}")

print(root)
print(len(names))
print("\n".join(sorted(failed)))
"""


def _child_env() -> dict[str, str]:
    """The child imports the ``novafabric`` this process does, not an installed one."""
    src = str(Path(novafabric.__file__).parents[1])
    inherited = os.environ.get("PYTHONPATH")
    return {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [src, inherited]))}


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the sweep forks")
def test_every_compliance_and_cli_module_imports_first() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _SWEEP],
        capture_output=True,
        text=True,
        timeout=600,
        env=_child_env(),
    )

    assert done.returncode == 0, done.stderr[-2000:]
    root, count, *failed = done.stdout.split("\n")
    assert Path(root) == Path(novafabric.__file__).parent, "another tree was swept"
    assert int(count) > 200, "the sweep found too few modules to be guarding anything"
    bad = [line for line in failed if line]
    assert not bad, f"{len(bad)} of {count} modules fail to import first:\n" + "\n".join(bad[:20])
