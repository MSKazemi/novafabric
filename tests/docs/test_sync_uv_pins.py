"""``scripts/sync_uv_pins.py``: every setup-uv ``version:`` follows the image's uv (#220).

Dependabot bumps the Dockerfile's ``uv`` stage but not ``setup-uv`` inputs, so its uv pull
request fails ``test_every_setup_uv_installs_the_image_uv`` until every ``version:`` follows.
The script makes that one command. These tests drive it on fixture trees (rewrite and
``--check`` modes, step shapes, malformed input) and check the real repository is in sync.
"""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "sync_uv_pins.py"

_spec = importlib.util.spec_from_file_location("sync_uv_pins", SCRIPT)
assert _spec and _spec.loader
sync_uv_pins = importlib.util.module_from_spec(_spec)
sys.modules["sync_uv_pins"] = sync_uv_pins
_spec.loader.exec_module(sync_uv_pins)

_SHA = "1db35dd8eee11c5894872e0b383ae6c406cf738d"

DOCKERFILE = (
    "FROM python:3.12-slim@sha256:" + "a" * 64 + " AS base\n"
    "FROM ghcr.io/astral-sh/uv:{tag}@sha256:" + "b" * 64 + " AS uv\n"
)

# Three step shapes: `- uses:` first, `uses:` after `name:`, and a step whose `with:` also
# carries python-version (which must not be touched). A setup-python step with its own
# `version`-like key, and a later step, must be left alone.
WORKFLOW = f"""name: CI
jobs:
  a:
    runs-on: ubuntu-24.04
    steps:
      - uses: astral-sh/setup-uv@{_SHA} # v10.4.0
        with:
          version: "{{v1}}"  # keep equal to the uv stage in deploy/docker/Dockerfile
          enable-cache: true
      - name: Set up uv
        uses: astral-sh/setup-uv@{_SHA} # v10.4.0
        with:
          python-version: "3.12"
          version: '{{v2}}'
      - uses: actions/setup-node@{_SHA} # v6.0.0
        with:
          version: "22"
      - run: echo done
"""

ACTION = f"""name: capture
runs:
  using: composite
  steps:
    - uses: astral-sh/setup-uv@{_SHA} # v10.4.0
      with:
        version: {{v3}}
"""


def make_tree(root: Path, *, tag: str = "0.14.1", pins: tuple[str, str, str] | None = None) -> Path:
    v1, v2, v3 = pins or (tag, tag, tag)
    files = {
        "deploy/docker/Dockerfile": DOCKERFILE.format(tag=tag),
        ".github/workflows/ci.yml": WORKFLOW.format(v1=v1, v2=v2),
        ".github/actions/capture/action.yml": ACTION.format(v3=v3),
        ".github/workflows/no-uv.yaml": "name: x\njobs: {}\n",
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def test_in_sync_tree_passes_and_rewrite_is_a_no_op(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path)
    before = snapshot(root)
    assert sync_uv_pins.main(["--root", str(root), "--check"]) == 0
    assert "all 3 setup-uv steps and 0 other image(s) use uv 0.14.1" in capsys.readouterr().out
    assert sync_uv_pins.main(["--root", str(root)]) == 0
    assert snapshot(root) == before


def test_check_lists_each_drifted_step_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path, pins=("0.13.10", "0.14.1", "0.13.10"))
    before = snapshot(root)
    assert sync_uv_pins.main(["--root", str(root), "--check"]) == 1
    err = capsys.readouterr().err
    assert ".github/workflows/ci.yml:8: '0.13.10'" in err
    assert ".github/actions/capture/action.yml:7: '0.13.10'" in err
    assert "ci.yml:14" not in err  # that step already matches
    assert "scripts/sync_uv_pins.py" in err
    assert snapshot(root) == before


def test_rewrite_keeps_quoting_comments_and_other_inputs(tmp_path: Path) -> None:
    root = make_tree(tmp_path / "actual", pins=("0.13.10", "0.13.9", "0.12.0"))
    assert sync_uv_pins.main(["--root", str(root)]) == 0
    assert snapshot(root) == snapshot(make_tree(tmp_path / "expected"))
    workflow = (root / ".github/workflows/ci.yml").read_text()
    assert 'version: "0.14.1"  # keep equal to the uv stage' in workflow
    assert "version: '0.14.1'" in workflow
    assert 'python-version: "3.12"' in workflow
    assert 'version: "22"' in workflow  # setup-node is not setup-uv
    assert sync_uv_pins.main(["--root", str(root), "--check"]) == 0


def test_crlf_line_endings_are_kept(tmp_path: Path) -> None:
    root = make_tree(tmp_path, pins=("0.1.0", "0.1.0", "0.1.0"))
    action = root / ".github/actions/capture/action.yml"
    action.write_bytes(action.read_bytes().replace(b"\n", b"\r\n"))
    assert sync_uv_pins.main(["--root", str(root)]) == 0
    data = action.read_bytes()
    assert b"version: 0.14.1\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")


def test_setup_uv_step_without_version_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path, pins=("0.1.0", "0.1.0", "0.1.0"))
    action = root / ".github/actions/capture/action.yml"
    action.write_text(action.read_text().replace("      with:\n        version: 0.1.0\n", ""))
    before = snapshot(root)
    assert sync_uv_pins.main(["--root", str(root)]) == 2
    assert "action.yml:5: setup-uv step has no `version:` input" in capsys.readouterr().err
    assert snapshot(root) == before  # nothing written, not even the other file's drift


def test_dockerfile_without_a_uv_stage_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path)
    (root / "deploy/docker/Dockerfile").write_text(
        "COPY --from=ghcr.io/astral-sh/uv:0.14.1 /uv /uv\n"
    )
    assert sync_uv_pins.main(["--root", str(root), "--check"]) == 2
    assert "no `FROM ghcr.io/astral-sh/uv:<tag>@sha256:` stage" in capsys.readouterr().err


def test_no_setup_uv_step_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_tree(tmp_path)
    (root / ".github/workflows/ci.yml").unlink()
    (root / ".github/actions/capture/action.yml").unlink()
    assert sync_uv_pins.main(["--root", str(root), "--check"]) == 2
    assert "no astral-sh/setup-uv step found" in capsys.readouterr().err


def test_the_repository_is_in_sync() -> None:
    """Every committed setup-uv step installs the Dockerfile's uv."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr


def test_script_is_executable_and_the_guard_names_it() -> None:
    assert os.stat(SCRIPT).st_mode & stat.S_IXUSR
    guard = REPO / "tests" / "docs" / "test_build_inputs_are_pinned.py"
    assert "scripts/sync_uv_pins.py" in guard.read_text(encoding="utf-8")


# --- Other images that build with the same uv (the SLURM test bed) -------------------------

FOLLOWER = Path("deploy/hpc/slurm-testbed/Dockerfile")
_FOLLOWER_TEXT = (
    "# comment kept\n"
    "FROM ghcr.io/astral-sh/uv:{ref} AS uv\n"
    "FROM ubuntu:24.04@sha256:" + "c" * 64 + "\n"
    "COPY --from=uv /uv /usr/local/bin/uv\n"
)
_IMAGE_REF = "0.14.1@sha256:" + "b" * 64


def _with_follower(root: Path, ref: str) -> Path:
    path = root / FOLLOWER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_FOLLOWER_TEXT.format(ref=ref), encoding="utf-8")
    return root


def test_a_follower_on_the_same_uv_image_is_in_sync(tmp_path: Path) -> None:
    root = _with_follower(make_tree(tmp_path), _IMAGE_REF)
    assert sync_uv_pins.main(["--check", "--root", str(root)]) == 0


@pytest.mark.parametrize(
    "ref",
    [
        "0.13.10@sha256:" + "b" * 64,  # older tag, same digest
        "0.14.1@sha256:" + "d" * 64,  # same tag, other digest
    ],
)
def test_a_follower_on_another_uv_image_is_drift_and_is_rewritten_exactly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], ref: str
) -> None:
    root = _with_follower(make_tree(tmp_path), ref)
    before = snapshot(root)
    assert sync_uv_pins.main(["--check", "--root", str(root)]) == 1
    assert f"{FOLLOWER}: uv stage {ref!r}" in capsys.readouterr().err
    assert snapshot(root) == before

    assert sync_uv_pins.main(["--root", str(root)]) == 0
    after = snapshot(root)
    assert after[str(FOLLOWER)] == _FOLLOWER_TEXT.format(ref=_IMAGE_REF)
    assert {k: v for k, v in after.items() if k != str(FOLLOWER)} == {
        k: v for k, v in before.items() if k != str(FOLLOWER)
    }
    assert sync_uv_pins.main(["--check", "--root", str(root)]) == 0


def test_a_follower_without_a_uv_stage_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path)
    (root / FOLLOWER).parent.mkdir(parents=True)
    (root / FOLLOWER).write_text("FROM ubuntu:24.04\n", encoding="utf-8")
    assert sync_uv_pins.main(["--check", "--root", str(root)]) == 2
    assert str(FOLLOWER) in capsys.readouterr().err


def test_the_slurm_test_bed_is_a_follower_and_uses_the_image_uv() -> None:
    assert FOLLOWER in sync_uv_pins.FOLLOWER_DOCKERFILES
    image = (REPO / "deploy/docker/Dockerfile").read_text(encoding="utf-8")
    bed = (REPO / FOLLOWER).read_text(encoding="utf-8")
    assert sync_uv_pins.image_uv_ref(bed, FOLLOWER) == sync_uv_pins.image_uv_ref(
        image, Path("deploy/docker/Dockerfile")
    )


@pytest.mark.parametrize(
    "text",
    [
        # A digest longer than 64 hex characters is not a valid pin, so it must not read as one.
        _FOLLOWER_TEXT.format(ref="0.14.1@sha256:" + "b" * 64 + "ff"),
        # A second uv stage could stay stale behind the first.
        _FOLLOWER_TEXT.format(ref=_IMAGE_REF)
        + "FROM ghcr.io/astral-sh/uv:0.1.0@sha256:"
        + "e" * 64
        + " AS uv2\n",
    ],
    ids=["digest-too-long", "two-uv-stages"],
)
def test_a_follower_without_exactly_one_valid_uv_stage_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    root = make_tree(tmp_path)
    (root / FOLLOWER).parent.mkdir(parents=True)
    (root / FOLLOWER).write_text(text, encoding="utf-8")
    before = snapshot(root)
    assert sync_uv_pins.main(["--root", str(root)]) == 2
    assert str(FOLLOWER) in capsys.readouterr().err
    assert snapshot(root) == before
