"""The push gate's digest is the same in every locale.

`scripts/test-gate.sh` hashes its file list in sorted order. `sort` orders by the caller's
locale, so one unchanged tree had one digest under `C.UTF-8` and another under `en_US.UTF-8`,
and a recorded full pass was not found by a push from a shell with a different locale.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

GATE = Path(__file__).resolve().parents[2] / "scripts" / "test-gate.sh"
# C orders "B" and "_" before "a"; a language locale does not.
NAMES = ("a.txt", "B.txt", "_c.txt")


def _language_locale() -> str:
    found = subprocess.run(["locale", "-a"], capture_output=True, text=True, check=False).stdout
    for name in found.split():
        if name.lower().replace("-", "") in {"en_us.utf8", "en_gb.utf8"}:
            return name
    pytest.skip("no language locale to compare with C on this machine")


def _gate(repo: Path, locale: str, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "LC_", "NOVA"))}
    done = subprocess.run(
        ["bash", str(repo / "scripts" / "test-gate.sh"), *args],
        cwd=repo,
        env={**env, "LC_ALL": locale},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_one_tree_has_one_digest(tmp_path: Path) -> None:
    if shutil.which("locale") is None:
        pytest.skip("no `locale` command")
    other = _language_locale()
    (tmp_path / "scripts").mkdir()
    shutil.copy(GATE, tmp_path / "scripts" / "test-gate.sh")
    for name in NAMES:
        (tmp_path / name).write_text(name, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)

    assert _gate(tmp_path, "C", "--print-digest") == _gate(tmp_path, other, "--print-digest")
