# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The release carries the offline browser verifier and its SHA-256.

The page's threat model tells users to compare its SHA-256 with one from a release
they trust, so the release has to publish one. `release.yml` attaches
`bundle-verifier.html`, built from the tagged commit, with a `sha256sum -c`
compatible `bundle-verifier.html.sha256`. These tests pin the step, run its real
script against a stub `gh`, and pin the docs that describe it.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

import pytest
import yaml
from _changelog import changelog_sections

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/release.yml"
PAGE = "bundle-verifier.html"
HASH = "bundle-verifier.html.sha256"
STEP_NAME = "Attach the browser verifier and its SHA-256"


def _steps() -> list[dict]:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return workflow["jobs"]["github-release"]["steps"]


def _step() -> dict:
    matches = [s for s in _steps() if s.get("name") == STEP_NAME]
    assert len(matches) == 1, (
        f"expected exactly one {STEP_NAME!r} step in release.yml, found {len(matches)}"
    )
    return matches[0]


def _code_only(body: str) -> str:
    return "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))


def test_the_release_job_attaches_both_files_after_the_release_exists() -> None:
    names = [s.get("name") for s in _steps()]
    assert names.index(STEP_NAME) > names.index("Create GitHub Release"), (
        "the assets can only be uploaded once the release exists"
    )
    body = _code_only(_step()["run"])
    assert "gh release upload" in body
    assert PAGE in body and HASH in body, "both the page and its .sha256 are attached"
    assert "--clobber" not in body, "an attached asset is never replaced"


def test_the_step_takes_the_page_from_the_tagged_checkout_and_pins_the_format() -> None:
    body = _code_only(_step()["run"])
    assert "docs/browser-verifier/bundle-verifier.html" in body
    assert "sha256sum -c" in body, "the step checks its own hash file before uploading"
    assert "${{" not in _step()["run"], "no expression interpolated into the script"
    assert "GH_TOKEN" in _step().get("env", {})


def test_the_release_job_keeps_least_privilege_and_pinned_actions() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["github-release"]
    assert job["permissions"] == {"contents": "write"}
    for step in job["steps"]:
        uses = step.get("uses")
        if uses:
            ref = uses.split("@", 1)[1].split()[0]
            assert len(ref) == 40, f"{uses} is not pinned by SHA"


def _run(
    tmp: Path,
    assets: str,
    *,
    page: bytes | None = b"<html>v</html>\n",
    published_sum: str | None = None,
    published_page: bytes | None = None,
):
    """Run the real step script in a scratch checkout against a stub `gh`."""
    work = tmp / "checkout"
    (work / "docs/browser-verifier").mkdir(parents=True)
    if page is not None:
        (work / "docs/browser-verifier" / PAGE).write_bytes(page)
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    log = tmp / "gh.log"
    capture = tmp / "uploaded"
    capture.mkdir()
    published = tmp / "published"
    published.mkdir()
    if published_sum is not None:
        (published / HASH).write_text(published_sum, encoding="utf-8")
    if published_page is not None:
        (published / PAGE).write_bytes(published_page)
    stub = bin_dir / "gh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1 $2" = "release view" ]; then\n'
        '  [ -n "$STUB_ASSETS" ] && printf "%s\\n" $STUB_ASSETS\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1 $2" = "release download" ]; then\n'
        "  while [ $# -gt 0 ]; do\n"
        '    case "$1" in --pattern) name="$2" ;; --dir) dir="$2" ;; esac\n'
        "    shift\n"
        "  done\n"
        '  [ -f "$STUB_PUBLISHED/$name" ] || { echo "download failed" >&2; exit 1; }\n'
        '  cp "$STUB_PUBLISHED/$name" "$dir/$name"\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1 $2" = "release upload" ]; then\n'
        '  echo "$@" >> "$STUB_LOG"\n'
        '  shift 3; cp "$@" "$STUB_CAPTURE"/\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    script = tmp / "step.sh"
    script.write_text("set -euo pipefail\n" + _step()["run"], encoding="utf-8")
    env = dict(os.environ)
    env.update(
        PATH=f"{bin_dir}:{env['PATH']}",
        GITHUB_REF_NAME="v0.0.0-test",
        GH_TOKEN="x",
        STUB_ASSETS=assets,
        STUB_LOG=str(log),
        STUB_CAPTURE=str(capture),
        STUB_PUBLISHED=str(published),
    )
    proc = subprocess.run(
        ["bash", str(script)],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return proc, log, capture


needs_tools = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("sha256sum") is None,
    reason="bash and sha256sum are required",
)


@needs_tools
def test_a_fresh_release_gets_the_page_and_a_matching_sha256_file() -> None:
    page = b"<html>the tagged page</html>\n"
    with tempfile.TemporaryDirectory() as d:
        proc, log, capture = _run(Path(d), "", page=page)
        assert proc.returncode == 0, proc.stderr
        assert "release upload v0.0.0-test" in log.read_text(encoding="utf-8")
        assert (capture / PAGE).read_bytes() == page
        line = (capture / HASH).read_text(encoding="utf-8")
        digest = hashlib.sha256(page).hexdigest()
        assert line == f"{digest}  {PAGE}\n", "format is '<hex>  <name>', two spaces"
        check = subprocess.run(
            ["sha256sum", "-c", HASH], cwd=capture, capture_output=True, text=True
        )
        assert check.returncode == 0, check.stderr


def _sum_line(page: bytes) -> str:
    return f"{hashlib.sha256(page).hexdigest()}  {PAGE}\n"


@needs_tools
def test_existing_assets_whose_hash_matches_the_tagged_page_are_left_alone() -> None:
    page = b"<html>the tagged page</html>\n"
    with tempfile.TemporaryDirectory() as d:
        proc, log, _ = _run(
            Path(d),
            f"{PAGE} {HASH} other.tar.gz",
            page=page,
            published_sum=_sum_line(page),
            published_page=page,
        )
        assert proc.returncode == 0, proc.stderr
        assert not log.exists(), "an attached asset is never uploaded again"


@needs_tools
def test_existing_assets_whose_hash_differs_from_the_tagged_page_fail() -> None:
    with tempfile.TemporaryDirectory() as d:
        proc, log, _ = _run(
            Path(d),
            f"{PAGE} {HASH}",
            page=b"<html>the tagged page</html>\n",
            published_sum=_sum_line(b"<html>another page</html>\n"),
            published_page=b"<html>the tagged page</html>\n",
        )
        assert proc.returncode == 1, proc.stdout
        assert "::error::" in proc.stderr
        assert "does not match" in proc.stderr
        assert not log.exists(), "a mismatch is reported, never overwritten"


@needs_tools
def test_an_existing_hash_that_cannot_be_downloaded_fails() -> None:
    with tempfile.TemporaryDirectory() as d:
        proc, log, _ = _run(Path(d), f"{PAGE} {HASH}", published_page=b"<html>v</html>\n")
        assert proc.returncode != 0
        assert not log.exists()


@needs_tools
def test_a_substituted_page_beside_a_correct_hash_fails() -> None:
    page = b"<html>the tagged page</html>\n"
    with tempfile.TemporaryDirectory() as d:
        proc, log, _ = _run(
            Path(d),
            f"{PAGE} {HASH}",
            page=page,
            published_sum=_sum_line(page),
            published_page=b"<html>another page</html>\n",
        )
        assert proc.returncode == 1, proc.stdout
        assert f"::error::{PAGE} on v0.0.0-test does not match" in proc.stderr
        assert not log.exists(), "a mismatch is reported, never overwritten"


@needs_tools
def test_an_existing_page_that_cannot_be_downloaded_fails() -> None:
    page = b"<html>v</html>\n"
    with tempfile.TemporaryDirectory() as d:
        proc, log, _ = _run(Path(d), f"{PAGE} {HASH}", page=page, published_sum=_sum_line(page))
        assert proc.returncode != 0
        assert not log.exists()


@needs_tools
@pytest.mark.parametrize("only", [PAGE, HASH])
def test_a_release_with_only_one_of_the_pair_fails_loudly(only: str) -> None:
    with tempfile.TemporaryDirectory() as d:
        proc, log, _ = _run(Path(d), only)
        assert proc.returncode != 0
        assert not log.exists()
        assert "only one" in proc.stderr + proc.stdout


@needs_tools
def test_a_tag_without_the_page_fails_instead_of_attaching_nothing() -> None:
    with tempfile.TemporaryDirectory() as d:
        proc, log, _ = _run(Path(d), "", page=None)
        assert proc.returncode != 0
        assert not log.exists()


def test_the_docs_describe_the_asset_and_label_it_by_release_state() -> None:
    """Before v0.114.0 is prepared the asset is planned; from then on the docs must stop saying so."""
    readme = (REPO / "docs/browser-verifier/README.md").read_text(encoding="utf-8")
    assert PAGE in readme and HASH in readme
    assert "sha256sum -c" in readme
    assert "is not signed or published as a release asset today" not in readme
    process = (REPO / "docs/release-process.md").read_text(encoding="utf-8")
    assert HASH in process and "release.yml" in process
    version = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    released = tuple(int(part) for part in version["project"]["version"].split(".")) >= (0, 114, 0)
    stale = ("no release carries these assets yet", "no release carries them yet")
    said = " ".join(f"{readme} {process}".split()).lower()
    if released:
        assert not [phrase for phrase in stale if phrase in said]
    else:
        assert "planned" in readme.lower(), "no release carries it yet, so it is planned"
    # The entry is in a fragment until the release is cut, then under a version heading.
    assert any(HASH in section for section in changelog_sections(REPO))
