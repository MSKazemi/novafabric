"""Which commit this NovaFabric was built from (``build_sha``).

A release candidate and the release cut from it carry the same version string, so
the version alone cannot tell them apart. Release builds therefore stamp the commit
into the wheel (``novafabric/_build_info.py``, written by ``scripts/build_stamp_hook.py``
at build time) and every consumer of the identity reads it here.

Resolution order, first hit wins:

1. ``NOVA_BUILD_SHA`` in the environment (a deploy pipeline's explicit override);
2. the stamp inside an installed, stamped build;
3. ``git rev-parse HEAD``, only when the package sits in a git source checkout
   (``src/novafabric`` next to a ``.git``). An installed package is never asked of
   whatever repository happens to contain its virtualenv;
4. ``"unknown"``.

Nothing here needs git or the network at runtime: step 3 is optional and every
failure falls through to ``"unknown"``. The value is never invented.
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
from pathlib import Path

UNKNOWN = "unknown"

#: A commit id: 7 to 40 lowercase hex digits. The stamp and the git fallback must match.
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

_STAMP_MODULE = "novafabric._build_info"
_git_sha_cache: str | None = None


def stamped_build_sha() -> str | None:
    """The commit stamped into this build, or ``None`` when the build is unstamped."""
    try:
        module = importlib.import_module(_STAMP_MODULE)
    except ImportError:
        return None
    value = getattr(module, "BUILD_SHA", None)
    if isinstance(value, str) and SHA_RE.fullmatch(value):
        return value
    return None


def _source_checkout_git_sha() -> str:
    package_dir = Path(__file__).resolve().parent
    # src/novafabric -> the repository root two levels up; a wheel in site-packages has
    # no such layout, and a stray .git above a virtualenv is not this package's history.
    if package_dir.parent.name != "src" or not (package_dir.parent.parent / ".git").exists():
        return UNKNOWN
    try:
        proc = subprocess.run(  # noqa: S603, S607 - fixed argv, no user input
            ["git", "-C", str(package_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except Exception:  # noqa: BLE001 - git absent, timeout, sandbox
        return UNKNOWN
    candidate = proc.stdout.strip()
    if proc.returncode == 0 and SHA_RE.fullmatch(candidate):
        return candidate
    return UNKNOWN


def detect_build_sha() -> str:
    """The build's commit id, or ``"unknown"`` (see the module docstring for the order)."""
    env_sha = os.environ.get("NOVA_BUILD_SHA", "").strip()
    if env_sha:
        return env_sha
    stamped = stamped_build_sha()
    if stamped is not None:
        return stamped
    global _git_sha_cache  # noqa: PLW0603
    if _git_sha_cache is None:
        _git_sha_cache = _source_checkout_git_sha()
    return _git_sha_cache
