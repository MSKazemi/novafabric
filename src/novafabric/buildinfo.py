"""Which commit this NovaFabric was built from (``build_sha``).

A release candidate and the release cut from it carry the same version string, so
the version alone cannot tell them apart. Release builds therefore stamp the commit
into the wheel (``novafabric/_build_info.py``, written by ``scripts/build_stamp_hook.py``
at build time) and every consumer of the identity reads it here.

Resolution order, first hit wins, each with the *source* that says how far to trust it:

1. ``NOVA_BUILD_SHA`` in the environment (a deploy pipeline's explicit override): ``"stamp"``;
2. the stamp inside an installed, stamped build: ``"stamp"``;
3. ``git rev-parse HEAD``, only when the package sits in a git source checkout
   (``src/novafabric`` next to a ``.git``): ``"git"``. This is where a developer's checkout
   is, not a release build, and it is never presented as one. An installed package is never
   asked of whatever repository happens to contain its virtualenv;
4. ``"unknown"``: ``"unknown"``.

Nothing here needs git or the network at runtime: step 3 is optional and every
failure falls through to ``"unknown"``. The value is never invented.
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

UNKNOWN = "unknown"

#: Where a build's commit came from: a release stamp (or an explicit ``NOVA_BUILD_SHA``),
#: a source checkout's git history, or nowhere.
SOURCE_STAMP = "stamp"
SOURCE_GIT = "git"
SOURCE_UNKNOWN = "unknown"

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


class BuildIdentity(NamedTuple):
    """The commit of this build and where it came from (``stamp``, ``git`` or ``unknown``)."""

    sha: str
    source: str

    def describe(self) -> str:
        """The parenthesised part of ``nova --version``; only a stamp is called a build."""
        if self.source == SOURCE_GIT:
            return f"git {self.sha}, not a release build"
        return f"build {self.sha}"


def detect_build() -> BuildIdentity:
    """The build's commit and its source (see the module docstring for the order)."""
    env_sha = os.environ.get("NOVA_BUILD_SHA", "").strip()
    if env_sha:
        return BuildIdentity(env_sha, SOURCE_STAMP)
    stamped = stamped_build_sha()
    if stamped is not None:
        return BuildIdentity(stamped, SOURCE_STAMP)
    global _git_sha_cache  # noqa: PLW0603
    if _git_sha_cache is None:
        _git_sha_cache = _source_checkout_git_sha()
    if _git_sha_cache != UNKNOWN:
        return BuildIdentity(_git_sha_cache, SOURCE_GIT)
    return BuildIdentity(UNKNOWN, SOURCE_UNKNOWN)


def detect_build_sha() -> str:
    """The build's commit id, or ``"unknown"``."""
    return detect_build().sha


def detect_build_sha_source() -> str:
    """``"stamp"``, ``"git"`` or ``"unknown"``: how far to trust :func:`detect_build_sha`."""
    return detect_build().source
