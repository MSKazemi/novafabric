"""The committed web bundles are built from the committed sources.

``src/novafabric/serve/static/`` is build output kept in git: the wheel ships it, and no
Python job builds it. A change in ``ui/dashboard/`` or ``packages/nova-dashboard/`` without a
rebuild would release the old pages. Each build writes a sha256 over its inputs into its
output, and this test computes the same digest from the tracked files:

* the dashboard: in its "About this console" chunk (``ui/dashboard/scripts/frontend-digest.mjs``);
* the topology viewer: ``topology/build-inputs.sha256`` (``packages/nova-dashboard/inputDigest.ts``).

The release version in the bundle is checked by ``test_serve_static_is_dashboard_only.py``.
Not covered: a change of ``copy-dashboard.mjs`` or of the toolchain outside the lock file.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
STATIC = REPO / "src/novafabric/serve/static"
DASHBOARD = REPO / "ui/dashboard"
VIEWER = REPO / "packages/nova-dashboard"
DASHBOARD_RULE = DASHBOARD / "scripts/frontend-digest.mjs"
VIEWER_RULE = VIEWER / "inputDigest.ts"


def _inputs(rule: Path) -> list[str]:
    """The list the build itself uses, so the two cannot name different inputs."""
    listed = re.search(r"DIGEST_INPUTS = \[(.*?)\]", rule.read_text(encoding="utf-8"), re.DOTALL)
    assert listed, f"{rule} has no DIGEST_INPUTS list"
    return re.findall(r"""["']([^"']+)["']""", listed.group(1))


def _tracked(root: Path, inputs: list[str]) -> list[str]:
    """Tracked files only: an editor's or a tool's stray file is no input.

    A file that a ``.gitignore`` names is no input either, also where a checkout tracks it:
    it is a local artefact, such as a demo signing key, that the committed build never had.
    """

    def listed(*options: str) -> set[str]:
        out = subprocess.run(
            ["git", "ls-files", "-z", *options, "--", *inputs],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout.decode()
        return {name for name in out.split("\0") if name}

    ignored = listed("-ci", "--exclude-per-directory=.gitignore")
    return sorted(name for name in listed() - ignored if (root / name).is_file())


def _digest(root: Path, names: list[str]) -> str:
    digest = hashlib.sha256()
    for name in sorted(names):
        body = (root / name).read_bytes()
        if b"\0" not in body:
            body = body.replace(b"\r\n", b"\n")
        digest.update(f"{name}\0{len(body)}\0".encode())
        digest.update(body)
    return digest.hexdigest()


def _dashboard_names(digest: str) -> bool:
    return any(digest in p.read_text(encoding="utf-8") for p in (STATIC / "_astro").glob("*.js"))


def test_the_dashboard_bundle_is_built_from_these_sources() -> None:
    digest = _digest(DASHBOARD, _tracked(DASHBOARD, _inputs(DASHBOARD_RULE)))
    assert _dashboard_names(digest), (
        f"src/novafabric/serve/static/ was not built from the current ui/dashboard/ ({digest}). "
        "Run `npm ci` in ui/dashboard/, then `make bundle`, and commit the result."
    )


def test_the_topology_viewer_is_built_from_these_sources() -> None:
    digest = _digest(VIEWER, _tracked(VIEWER, _inputs(VIEWER_RULE)))
    written = STATIC / "topology/build-inputs.sha256"
    built_from = written.read_text(encoding="utf-8").strip() if written.is_file() else "no digest"
    assert built_from == digest, (
        "src/novafabric/serve/static/topology/ was not built from the current "
        "packages/nova-dashboard/. Run `npm ci` there, then `make topology-build`, and commit "
        "the result."
    )


@pytest.mark.parametrize("page", ["index.html", "404.html"])
def test_the_pages_copied_as_they_are_match_their_source(page: str) -> None:
    """They are no build input: ``copy-dashboard.mjs`` copies them from ``serve-shell/``."""
    source = (DASHBOARD / "serve-shell" / page).read_text(encoding="utf-8")
    assert (STATIC / page).read_text(encoding="utf-8") == source


@pytest.mark.parametrize("rule", [DASHBOARD_RULE, VIEWER_RULE], ids=["dashboard", "viewer"])
def test_the_inputs_hold_the_sources_the_lock_file_and_the_configuration(rule: Path) -> None:
    inputs = _inputs(rule)
    assert {"src", "package.json", "package-lock.json", "tsconfig.json"} <= set(inputs)
    assert any(".config." in name for name in inputs)
    root = DASHBOARD if rule is DASHBOARD_RULE else VIEWER
    assert len(_tracked(root, inputs)) > 20  # not a vacuous digest


def test_the_digest_changes_with_the_sources_and_not_with_the_checkout(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    page = tmp_path / "src/a.ts"
    icon = tmp_path / "icon.png"
    page.write_bytes(b"one\ntwo\n")
    icon.write_bytes(b"\0\r\n")
    names = ["src/a.ts", "icon.png"]
    before = _digest(tmp_path, names)

    page.write_bytes(b"one\r\ntwo\r\n")  # a checkout with Windows line endings
    page.chmod(0o700)
    assert _digest(tmp_path, names[::-1]) == before
    icon.write_bytes(b"\0\n")  # binary: every byte counts
    assert _digest(tmp_path, names) != before
    icon.write_bytes(b"\0\r\n")
    page.write_bytes(b"one\nthree\n")
    assert _digest(tmp_path, names) != before
    assert not _dashboard_names("0" * 64)  # the look-up can fail
