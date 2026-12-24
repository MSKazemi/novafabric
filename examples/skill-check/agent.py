"""Scripted 'agent' that checks a skill file before it follows it (experimental).

No model, no network, no key. It shows the order of the steps: pin the skill with
``record.skill``, stop unless the answer is ``match``, and act only on the action
and the capsule that the user names on the command line.

    nova capture -- python agent.py SKILL.md                       # checks, does nothing
    nova capture -- python agent.py SKILL.md validate <capsule>    # checks, then validates

``SKILL_REF`` picks the registry version, by default ``prompt:inspect@production``.
Exit codes: 0 done, 2 wrong usage, 3 the skill was not followed; otherwise what
``nova`` returned.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

from novafabric.capture import record

#: Fixed here and not read from the skill: its text cannot add a command.
ACTIONS = ("validate", "verify")
REFUSED = 3


def load_checked_skill(ref: str, path: Path) -> str | None:
    """The skill text if the registry agrees with the file, else ``None``."""
    check = record.skill(ref, path)
    if check is None:
        print("skill: not checked (run this under `nova capture`)")
        return None
    print(f"skill: {check['status']} ({ref})")
    if check["status"] != "match":
        return None
    data = path.read_bytes()
    # The file can change between the check and this read: use only the bytes checked.
    if "sha256:" + hashlib.sha256(data).hexdigest() != check["file_sha256"]:
        print("skill: the file changed after the check")
        return None
    return data.decode("utf-8")


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 3) or (len(argv) == 3 and argv[1] not in ACTIONS):
        print(f"usage: agent.py SKILL.md [{'|'.join(ACTIONS)} CAPSULE]", file=sys.stderr)
        return 2
    ref = os.environ.get("SKILL_REF", "prompt:inspect@production")
    if load_checked_skill(ref, Path(argv[0])) is None:
        print("agent: the skill was not followed")
        return REFUSED
    if len(argv) == 1:
        print("agent: no action named, so nothing was done")
        return 0
    _, action, capsule = argv
    print(f"agent: the user asked for `{action}`", flush=True)
    cli = [sys.executable, "-c", "from novafabric.cli.main import app; app()"]
    return subprocess.run([*cli, action, "--", capsule], check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
