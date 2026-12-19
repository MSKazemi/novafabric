"""Hatchling build hook: stamp the commit a wheel is built from into the wheel.

A release candidate and the release cut from it carry the same version string. This
hook writes ``novafabric/_build_info.py`` (``BUILD_SHA = "<commit>"``) into the wheel so
``nova --version`` and ``/api/version`` can tell them apart (``novafabric.buildinfo``
reads it).

The commit comes from ``NOVA_BUILD_SHA`` (a release pipeline, or a Docker build with no
``.git`` in its context), else ``git rev-parse HEAD`` of the source tree. With neither,
nothing is stamped and the build reports ``"unknown"``: the commit is never invented.
A release build sets ``NOVA_REQUIRE_BUILD_SHA=1``, which turns "nothing to stamp" into a
build failure. An invalid ``NOVA_BUILD_SHA`` always fails the build.

Only the standard wheel is stamped, never an editable install, and the repository never
holds the stamp file. Pure stdlib, no network. The functions are importable so tests can
run them without hatchling.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from hatchling.builders.hooks.plugin.interface import BuildHookInterface
except ImportError:  # pragma: no cover - tests import the pure functions without hatchling
    BuildHookInterface = object  # type: ignore[assignment,misc]

SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
STAMP_PATH_IN_WHEEL = "novafabric/_build_info.py"
ENV_SHA = "NOVA_BUILD_SHA"
ENV_REQUIRE = "NOVA_REQUIRE_BUILD_SHA"


class BuildStampError(RuntimeError):
    """The build was asked for a stamp it cannot honestly produce."""


def _git_head(root: Path) -> str | None:
    try:
        proc = subprocess.run(  # noqa: S603, S607 - fixed argv
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:  # noqa: BLE001 - git absent, timeout
        return None
    candidate = proc.stdout.strip()
    return candidate if proc.returncode == 0 and SHA_RE.fullmatch(candidate) else None


def resolve_build_sha(env: Mapping[str, str], root: Path) -> str | None:
    """The commit to stamp, or ``None`` when none is known and none is required."""
    explicit = env.get(ENV_SHA, "").strip()
    if explicit:
        if not SHA_RE.fullmatch(explicit):
            raise BuildStampError(
                f"{ENV_SHA}={explicit!r} is not a commit id (7 to 40 lowercase hex digits)"
            )
        return explicit
    sha = _git_head(root)
    if sha is None and env.get(ENV_REQUIRE, "").strip() == "1":
        raise BuildStampError(
            f"{ENV_REQUIRE}=1 but no commit is known: set {ENV_SHA} or build from a git checkout"
        )
    return sha


def render_stamp(sha: str) -> str:
    """The text of ``novafabric/_build_info.py``."""
    if not SHA_RE.fullmatch(sha):
        raise BuildStampError(f"refusing to stamp {sha!r}: not a commit id")
    return (
        '"""Written at build time by scripts/build_stamp_hook.py. Not in the source tree."""\n'
        f'BUILD_SHA = "{sha}"\n'
    )


class CustomBuildHook(BuildHookInterface):  # type: ignore[misc]
    PLUGIN_NAME = "custom"

    _tmp: str | None = None

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if self.target_name != "wheel" or version != "standard":
            return
        sha = resolve_build_sha(os.environ, Path(self.root))
        if sha is None:
            return
        self._tmp = tempfile.mkdtemp(prefix="nova-build-stamp-")
        stamp = Path(self._tmp) / "_build_info.py"
        stamp.write_text(render_stamp(sha), encoding="utf-8")
        build_data["force_include"][str(stamp)] = STAMP_PATH_IN_WHEEL

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None
