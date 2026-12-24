"""A stand-in for ``logger``: what the Slurm scripts tell syslog, without this machine's syslog."""

from __future__ import annotations

from pathlib import Path

_SCRIPT = """#!/bin/sh
printf '%s\\n' "$*" >> "{log}"
{then}
"""


def install(bin_dir: Path, *, then: str = "exit 0") -> Path:
    """Put it in *bin_dir*; the returned file gets one line, the arguments, for each call."""
    bin_dir.mkdir(exist_ok=True)
    log = bin_dir / "syslog"
    script = bin_dir / "logger"
    script.write_text(_SCRIPT.format(log=log, then=then), encoding="utf-8")
    script.chmod(0o755)
    return log
