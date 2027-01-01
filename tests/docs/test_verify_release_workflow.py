"""The post-publication release check, ``verify-release.yml`` (#221).

The workflow checks PyPI, the GHCR image and the Helm OCI chart of a release from a clean
runner, writes a release manifest from what those channels serve, signs it keyless and
attaches it to the GitHub Release. These tests hold its shape (triggers, least privilege per
job, every channel checked, no asset ever replaced, the signer identity the docs tell users
to pin) and run its three decision scripts against stubbed inputs: which release to check,
which PyPI files are acceptable, and whether to sign and attach.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "verify-release.yml"
DOC = REPO / "docs" / "release-manifest.md"
SIGNER_IDENTITY = (
    "https://github.com/$GITHUB_REPOSITORY/.github/workflows/verify-release.yml@refs/heads/main"
)
DOC_IDENTITY = (
    "https://github.com/MSKazemi/novafabric/.github/workflows/verify-release.yml@refs/heads/main"
)

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _doc() -> dict[Any, Any]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def _jobs() -> dict[str, dict[str, Any]]:
    jobs = _doc()["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def _needs(job: dict[str, Any]) -> set[str]:
    needs = job.get("needs") or []
    return {needs} if isinstance(needs, str) else set(needs)


def _step(job: str, name_start: str) -> dict[str, Any]:
    matches = [s for s in _jobs()[job]["steps"] if str(s.get("name", "")).startswith(name_start)]
    assert len(matches) == 1, f"{job}: expected one step named {name_start!r}"
    return matches[0]


def _runs(job: str) -> str:
    return "\n".join(str(s["run"]) for s in _jobs()[job]["steps"] if "run" in s)


# ---------------------------------------------------------------------------
# Shape
# ---------------------------------------------------------------------------


def test_triggers_are_the_daily_schedule_and_a_manual_run_only() -> None:
    doc = _doc()
    on: Any = doc.get("on", doc.get(True))
    assert set(on) == {"schedule", "workflow_dispatch"}, on
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["attach"]["default"] is False, "a manual run must not attach by default"
    assert inputs["version"]["default"] == ""


def test_each_job_holds_only_the_permission_it_uses() -> None:
    assert _doc()["permissions"] == {}
    jobs = _jobs()
    assert set(jobs) == {"check", "mirror", "smoke", "compose", "compose-smoke", "sign", "attach"}
    assert jobs["mirror"]["permissions"] == {"contents": "read", "actions": "read"}, "read only"
    assert jobs["check"]["permissions"] == {"contents": "read", "attestations": "read"}
    assert jobs["compose"]["permissions"] == {"contents": "read"}, "no signing, no upload"
    assert jobs["smoke"]["permissions"] == {}, "the job that runs downloaded code holds no token"
    assert jobs["compose-smoke"]["permissions"] == {}, "it runs the image and the tagged preflight"
    assert jobs["sign"]["permissions"] == {"id-token": "write"}
    assert jobs["attach"]["permissions"] == {"contents": "write"}


def test_signing_and_attaching_run_only_after_the_check_decides_so() -> None:
    jobs = _jobs()
    assert _needs(jobs["smoke"]) == {"check"}
    assert _needs(jobs["compose"]) == {"check"}
    assert _needs(jobs["compose-smoke"]) == {"compose"}
    assert _needs(jobs["sign"]) == {"check", "smoke", "compose", "compose-smoke"}
    assert _needs(jobs["attach"]) == {"check", "compose", "compose-smoke", "sign"}
    for name in ("sign", "attach"):
        cond = " ".join(str(jobs[name]["if"]).split())
        assert "github.repository == 'MSKazemi/novafabric'" in cond
        assert "needs.check.outputs.attach == 'true'" in cond
        assert (
            "(needs.compose.result == 'success' && needs.compose-smoke.result == 'success'"
            " && needs.compose.outputs.attach == 'true')"
        ) in cond
        # A failed compose job must not hold back the manifest, but nothing may run
        # after a cancelled run or a failed check.
        assert cond.startswith("!cancelled()")
        assert "always()" not in cond, f"{name} must be skipped when an earlier job fails"
    sign_cond = " ".join(str(jobs["sign"]["if"]).split())
    assert "needs.check.result == 'success' && needs.smoke.result == 'success'" in sign_cond
    assert "needs.sign.result == 'success'" in " ".join(str(jobs["attach"]["if"]).split())


def test_the_mirror_is_checked_against_the_ghcr_digest_on_its_own() -> None:
    jobs = _jobs()
    mirror = jobs["mirror"]
    assert _needs(mirror) == {"check"}
    # Its failure fails the run (and alerts) but holds back no signed asset: GHCR is canonical.
    for name, job in jobs.items():
        assert "mirror" not in _needs(job), f"{name} must not depend on the optional mirror"
    step = _step("mirror", "Docker Hub mirror")
    assert "scripts/check_release_mirror.py" in step["run"]
    assert step["env"]["IMAGE_DIGEST"] == "${{ needs.check.outputs.image-digest }}"
    assert step["env"]["MIRROR"] == "docker.io/${{ vars.DOCKERHUB_REPO || 'kazemi/novafabric' }}"
    assert "secrets." not in yaml.safe_dump(mirror), "the check needs no publishing credential"
    assert "docker/login-action" not in yaml.safe_dump(mirror)


@needs_bash
@pytest.mark.parametrize("status", [0, 1, 2])
def test_the_mirror_step_fails_when_the_check_fails(tmp_path: Path, status: int) -> None:
    """The step pipes into ``tee``: without pipefail a failed check would pass the job."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "python3"
    stub.write_text(f"#!/bin/sh\necho verdict\nexit {status}\n", encoding="utf-8")
    stub.chmod(0o755)
    step = _step("mirror", "Docker Hub mirror")
    env = {
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "TAG": "v1.2.3",
        "GIT_SHA": "a" * 40,
        "SIGNER": "release-image.yml",
        "MIRROR": "docker.io/kazemi/novafabric",
        "IMAGE_DIGEST": "sha256:" + "b" * 64,
    }
    proc, _ = _run_step(tmp_path, step, env, path_prefix=bin_dir)
    assert proc.returncode == status, proc.stderr
    assert (tmp_path / "summary").read_text(encoding="utf-8") == "verdict\n"
    assert not {"continue-on-error", "if"} & set(step), "the verdict must reach the job"
    assert "continue-on-error" not in _jobs()["mirror"]


def test_the_check_job_covers_every_channel_and_writes_the_manifest_last() -> None:
    script = _runs("check")
    for needle in (
        "https://pypi.org/pypi/novafabric/$VERSION/json",
        "sha256sum -c",
        ".github/workflows/publish-pypi.yml",
        'cosign verify "$ref"',
        '--certificate-github-workflow-sha "$GIT_SHA"',
        'gh attestation verify "oci://$ref"',
        'helm pull "$CHART"',
        'git archive "$TAG" deploy/helm/novafabric',
        'helm template nova "$chart"',
    ):
        assert needle in script, f"check job lost: {needle}"
    # the PyPI files, the image and (from the first signed chart) the chart
    assert script.count('--source-digest "$GIT_SHA"') == 3, "every attestation binds the commit"
    generate = script.index("release_manifest.py generate")
    assert script.index("release_manifest.py verify", generate) > generate
    for channel in ("cosign verify", "helm pull", "gh attestation verify"):
        assert script.index(channel) < generate, (
            f"{channel} must run before the manifest is written"
        )


def test_downloaded_code_runs_only_in_the_smoke_job() -> None:
    check, smoke = _runs("check"), _runs("smoke")
    for runner in ("docker run", "pip install", "nf-venv/bin/nova"):
        assert runner not in check, f"check job runs downloaded code: {runner}"
        assert runner in smoke
    assert "--only-binary :all:" in smoke, "no sdist build step may run"
    assert "release-manifest" not in smoke, "the smoke job must not touch the manifest"


def test_the_ghcr_namespace_is_derived_from_the_repository_owner() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "ghcr.io/mskazemi" not in text.lower()
    assert 'owner="${GITHUB_REPOSITORY_OWNER,,}"' in text


def test_the_signer_identity_is_pinned_and_matches_the_docs() -> None:
    sign = _runs("sign")
    assert "cosign sign-blob --yes" in sign
    for script in (
        sign,
        str(_step("check", "Compare with the manifest")["run"]),
        str(_step("compose", "Compare with the Compose bundle")["run"]),
    ):
        assert f'--certificate-identity "{SIGNER_IDENTITY}"' in script
        assert '--certificate-oidc-issuer "$OIDC_ISSUER"' in script
    assert _doc()["env"]["OIDC_ISSUER"] == "https://token.actions.githubusercontent.com"
    text = DOC.read_text(encoding="utf-8")
    assert DOC_IDENTITY in text, "docs/release-manifest.md must give users the signer identity"
    assert "certificate-identity-regexp" not in text, "users must pin the exact identity"


def test_an_attached_asset_is_never_replaced() -> None:
    attach = _runs("attach")
    assert attach.count("gh release upload") == 1
    assert "--clobber" not in attach
    everywhere = WORKFLOW.read_text(encoding="utf-8")
    assert "--clobber" not in everywhere
    assert everywhere.count("gh release upload") == 1
    assert "gh release delete" not in everywhere


# ---------------------------------------------------------------------------
# Decision scripts, run against stubs
# ---------------------------------------------------------------------------


def _gh_stub(tmp_path: Path, tag: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!/bin/sh\necho '{tag}'\n", encoding="utf-8")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return bin_dir


# git with no global or system config, so a developer's settings cannot change what these
# tests observe: an `init.templateDir` that installs a pre-commit identity guard refuses the
# fixture's commit, and settings such as `commit.gpgSign` or `tar.umask` change commands and
# bytes.
HERMETIC_GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _run_step(
    tmp_path: Path, step: dict[str, Any], env: dict[str, str], path_prefix: Path | None = None
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    full_env = {
        **os.environ,
        "GITHUB_OUTPUT": str(out),
        "GITHUB_REPOSITORY": "MSKazemi/novafabric",
        "GITHUB_REPOSITORY_OWNER": "MSKazemi",
        **HERMETIC_GIT_ENV,
        **env,
    }
    if path_prefix is not None:
        full_env["PATH"] = f"{path_prefix}{os.pathsep}{full_env['PATH']}"
    proc = subprocess.run(
        ["bash", "-e", "-c", str(step["run"])],
        cwd=tmp_path,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    lines = out.read_text(encoding="utf-8").splitlines()
    return proc, dict(line.split("=", 1) for line in lines if "=" in line)


@needs_bash
@pytest.mark.parametrize(
    ("given", "latest", "version"),
    [("0.110.0", "v9.9.9", "0.110.0"), ("", "v0.111.0", "0.111.0")],
)
def test_the_release_is_the_input_or_the_latest_one(
    tmp_path: Path, given: str, latest: str, version: str
) -> None:
    proc, outputs = _run_step(
        tmp_path,
        _step("check", "Resolve the release"),
        {"INPUT_VERSION": given},
        _gh_stub(tmp_path, latest),
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {
        "version": version,
        "tag": f"v{version}",
        "image": "ghcr.io/mskazemi/novafabric",
        "chart": "oci://ghcr.io/mskazemi/charts/novafabric",
    }


@needs_bash
@pytest.mark.parametrize(
    ("given", "latest"),
    [
        ("latest", "v0.1.0"),
        ("0.110", "v0.1.0"),
        ("0.110.0; touch pwned", "v0.1.0"),
        ("v0.110.0", "v0.1.0"),
        ("0.110.0\nversion=9.9.9rc1", "v0.1.0"),
        ("", "v0.110.0\nv0.111.0"),
        ("", "nightly"),
        ("", ""),
    ],
)
def test_anything_but_a_plain_release_version_is_refused(
    tmp_path: Path, given: str, latest: str
) -> None:
    proc, outputs = _run_step(
        tmp_path,
        _step("check", "Resolve the release"),
        {"INPUT_VERSION": given},
        _gh_stub(tmp_path, latest),
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert outputs == {}
    assert not (tmp_path / "pwned").exists()


@needs_bash
@pytest.mark.parametrize(
    ("ref", "event", "attach_input", "present", "expected"),
    [
        ("refs/heads/main", "schedule", "", "false", "true"),
        ("refs/heads/main", "schedule", "", "true", "false"),
        ("refs/heads/main", "workflow_dispatch", "false", "false", "false"),
        ("refs/heads/main", "workflow_dispatch", "true", "false", "true"),
        ("refs/heads/main", "workflow_dispatch", "true", "true", "false"),
        ("refs/heads/feature", "workflow_dispatch", "true", "false", "false"),
        ("refs/heads/feature", "schedule", "", "false", "false"),
    ],
)
def test_sign_and_attach_only_from_main_when_nothing_is_attached(
    tmp_path: Path, ref: str, event: str, attach_input: str, present: str, expected: str
) -> None:
    proc, outputs = _run_step(
        tmp_path,
        _step("check", "Decide whether to sign and attach"),
        {
            "GITHUB_REF": ref,
            "EVENT_NAME": event,
            "INPUT_ATTACH": attach_input,
            "PRESENT": present,
        },
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"attach": expected}


@needs_bash
@pytest.mark.parametrize(
    "assets",
    [
        "release-manifest.json",
        "release-manifest.json.sigstore.json",
        "release-manifestXjson\nrelease-manifest.json.sigstore.json",
    ],
)
def test_only_one_of_the_two_attached_assets_fails_with_the_recovery(
    tmp_path: Path, assets: str
) -> None:
    stub = _gh_stub(tmp_path, assets)
    proc, outputs = _run_step(
        tmp_path, _step("check", "Compare with the manifest"), {"TAG": "v1.2.3"}, stub
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "interrupted upload" in proc.stdout
    assert outputs == {}


@needs_bash
def test_no_attached_asset_means_not_present(tmp_path: Path) -> None:
    stub = _gh_stub(tmp_path, "novafabric-1.2.3.tar.gz")
    proc, outputs = _run_step(
        tmp_path, _step("check", "Compare with the manifest"), {"TAG": "v1.2.3"}, stub
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"present": "false"}


def _pypi_checker() -> str:
    run = str(_step("check", "PyPI - download")["run"])
    match = re.search(r"<<'PY'\n(?P<code>.*?)\nPY\n", run, re.DOTALL)
    assert match, "the PyPI file check moved; update this test"
    return match.group("code")


def _pypi_entry(name: str, **over: Any) -> dict[str, Any]:
    entry = {
        "filename": name,
        "yanked": False,
        "digests": {"sha256": "a" * 64},
        "url": f"https://files.pythonhosted.org/packages/xx/{name}",
    }
    entry.update(over)
    return entry


WHEEL = "novafabric-1.2.3-py3-none-any.whl"
SDIST = "novafabric-1.2.3.tar.gz"


def _check_pypi(tmp_path: Path, urls: list[dict[str, Any]]) -> subprocess.CompletedProcess[str]:
    data = tmp_path / "pypi.json"
    data.write_text(json.dumps({"urls": urls}), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", "-c", _pypi_checker(), "1.2.3", str(data)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_pypi_files_listed_with_their_digest_and_url(tmp_path: Path) -> None:
    proc = _check_pypi(tmp_path, [_pypi_entry(SDIST), _pypi_entry(WHEEL)])
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert [line.split()[1] for line in lines] == [WHEEL, SDIST]
    assert all(line.split()[0] == "a" * 64 for line in lines)


@pytest.mark.parametrize(
    ("urls", "message"),
    [
        ([_pypi_entry(WHEEL)], f"missing {SDIST}"),
        ([_pypi_entry(SDIST)], f"missing {WHEEL}"),
        ([], "missing"),
        ([_pypi_entry(WHEEL, yanked=True), _pypi_entry(SDIST)], "is yanked"),
        (
            [_pypi_entry(WHEEL), _pypi_entry(SDIST), _pypi_entry("novafabric-1.2.3-cp312-x.whl")],
            "unexpected file",
        ),
        ([_pypi_entry(WHEEL), _pypi_entry("../../etc/passwd")], "unexpected file"),
        ([_pypi_entry(WHEEL, digests={"sha256": "x"}), _pypi_entry(SDIST)], "bad sha256"),
        (
            [_pypi_entry(WHEEL, url="https://evil.example/w.whl"), _pypi_entry(SDIST)],
            "unexpected host",
        ),
    ],
)
def test_pypi_files_that_are_missing_yanked_or_odd_fail_the_check(
    tmp_path: Path, urls: list[dict[str, Any]], message: str
) -> None:
    proc = _check_pypi(tmp_path, urls)
    assert proc.returncode != 0
    assert message in proc.stderr
    assert proc.stdout == ""


# ---------------------------------------------------------------------------
# The Compose bundle (#230)
# ---------------------------------------------------------------------------

BUNDLE_SOURCES = (
    "scripts/build_compose_bundle.py",
    "scripts/compose_preflight.py",
    "deploy/docker/release",
)
IMAGE = "ghcr.io/mskazemi/novafabric"
IMAGE_DIGEST = "sha256:" + "ab" * 32


def test_the_compose_bundle_is_built_from_the_tag_and_pinned_to_the_checked_image() -> None:
    build = str(_step("compose", "Build the Compose bundle")["run"])
    for needle in (
        'git archive "$GIT_SHA" "${paths[@]}"',
        'epoch=$(git log -1 --format=%ct "$GIT_SHA")',
        'SOURCE_DATE_EPOCH="$epoch"',
        '--digest "$IMAGE=$IMAGE_DIGEST"',
        "tagsrc/scripts/build_compose_bundle.py check",
    ):
        assert needle in build, f"compose build lost: {needle}"
    assert "python3 scripts/build_compose_bundle.py" not in build, "main's builder must not be used"
    env = _step("compose", "Build the Compose bundle")["env"]
    assert env["IMAGE_DIGEST"] == "${{ needs.check.outputs.image-digest }}"
    compare = str(_step("compose", "Compare with the Compose bundle")["run"])
    assert "cosign verify-blob" in compare
    assert 'cmp -s <(gzip -dc "published/$FILE") <(gzip -dc "compose/$FILE")' in compare
    # Process substitution drops gzip's exit status: test both streams first.
    assert compare.index('gzip -t "published/$FILE" "compose/$FILE"') < compare.index("cmp -s")


def _tagged_repo(
    tmp_path: Path, with_builder: bool, image_tag: str = "@VERSION@"
) -> tuple[Path, str]:
    """A clone whose origin holds tag v1.2.3, as the compose job's checkout sees it.

    The clone's own copy of the builder (what ``main`` would hold) exits 3, so a step
    that ran it instead of the tagged one fails.
    """
    origin, work = tmp_path / "origin", tmp_path / "work"
    git = ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid"]
    git_env = {**os.environ, **HERMETIC_GIT_ENV}
    subprocess.run(["git", "init", "-q", str(origin)], check=True, env=git_env)
    (origin / "README").write_text("fixture\n", encoding="utf-8")
    if with_builder:
        for rel in BUNDLE_SOURCES:
            src = REPO / rel
            if src.is_dir():
                shutil.copytree(src, origin / rel)
            else:
                (origin / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, origin / rel)
        compose = origin / "deploy" / "docker" / "release" / "compose.yaml"
        text = compose.read_text(encoding="utf-8")
        assert text.count(f"{IMAGE}:@VERSION@") == 1
        compose.write_text(text.replace(f"{IMAGE}:@VERSION@", f"{IMAGE}:{image_tag}"), encoding="utf-8")
    subprocess.run([*git, "-C", str(origin), "add", "-A"], check=True, env=git_env)
    env = {**git_env, "GIT_COMMITTER_DATE": "@1700000000 +0000", "GIT_AUTHOR_DATE": "@1700000000 +0000"}
    subprocess.run([*git, "-C", str(origin), "commit", "-q", "-m", "fixture"], check=True, env=env)
    subprocess.run([*git, "-C", str(origin), "tag", "v1.2.3"], check=True, env=git_env)
    sha = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=git_env,
    ).stdout.strip()
    subprocess.run(
        ["git", "clone", "-q", "--no-tags", "--depth", "1", origin.as_uri(), str(work)],
        check=True,
        env=git_env,
    )
    if with_builder:
        (work / "scripts" / "build_compose_bundle.py").write_text(
            "import sys\nsys.exit(3)\n", encoding="utf-8"
        )
    return work, sha


def _build(
    work: Path, sha: str, image: str = IMAGE, version: str = "1.2.3"
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    return _run_step(
        work,
        _step("compose", "Build the Compose bundle"),
        {
            "VERSION": version,
            "TAG": "v1.2.3",
            "GIT_SHA": sha,
            "IMAGE": image,
            "IMAGE_DIGEST": IMAGE_DIGEST,
            "GITHUB_STEP_SUMMARY": str(work / "summary.md"),
        },
    )


@needs_bash
def test_a_tag_with_the_builder_gets_a_checked_bundle_pinned_to_the_image(tmp_path: Path) -> None:
    work, sha = _tagged_repo(tmp_path, with_builder=True)
    proc, outputs = _build(work, sha)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert outputs == {"built": "true", "file": "novafabric-compose-1.2.3.tar.gz"}
    bundle = work / "compose" / "novafabric-compose-1.2.3.tar.gz"
    info = json.loads(
        subprocess.run(
            ["tar", "-xOzf", str(bundle), "novafabric-compose-1.2.3/bundle.json"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    assert f"{IMAGE}:1.2.3@{IMAGE_DIGEST}" in info["images"]
    assert sorted(p.name for p in (work / "compose").iterdir()) == [bundle.name]
    # Reproducible: the same tag and digest rebuild the same bytes.
    first = bundle.read_bytes()
    proc, _ = _build(work, sha)
    assert proc.returncode == 0, proc.stderr
    assert bundle.read_bytes() == first


@needs_bash
@pytest.mark.parametrize("version", ["0.109.0", "0.9.12", "0.109.99"])
def test_a_release_before_the_builder_gets_no_bundle(tmp_path: Path, version: str) -> None:
    work, sha = _tagged_repo(tmp_path, with_builder=False)
    proc, outputs = _build(work, sha, version=version)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert outputs == {"built": "false"}
    assert not (work / "compose").exists()


@needs_bash
@pytest.mark.parametrize("version", ["0.110.0", "0.110.1", "1.2.3", "0.1100.0"])
def test_a_release_from_0_110_0_without_the_builder_fails_the_run(
    tmp_path: Path, version: str
) -> None:
    # A rename of the builder or its template must not silently stop the bundle.
    work, sha = _tagged_repo(tmp_path, with_builder=False)
    proc, outputs = _build(work, sha, version=version)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "every release from 0.110.0 on ships a Compose bundle" in proc.stdout
    assert outputs == {}


@needs_bash
def test_a_tag_that_moved_since_the_check_is_refused(tmp_path: Path) -> None:
    work, _ = _tagged_repo(tmp_path, with_builder=True)
    proc, outputs = _build(work, "0" * 40)
    assert proc.returncode == 1
    assert "moved since the check job" in proc.stdout
    assert outputs == {}


@needs_bash
def test_a_template_that_pins_another_release_of_the_image_is_refused(tmp_path: Path) -> None:
    # The tagged template must deploy the release being checked: a fixed tag there
    # would ship a bundle that runs an image this run never verified.
    work, sha = _tagged_repo(tmp_path, with_builder=True, image_tag="9.9.9")
    proc, outputs = _build(work, sha)
    assert proc.returncode != 0
    assert "expected" in proc.stderr and "1.2.3" in proc.stderr, proc.stderr
    assert outputs == {}


@needs_bash
def test_a_release_checked_under_another_namespace_gets_no_bundle(tmp_path: Path) -> None:
    # The template names ghcr.io/mskazemi/novafabric. Under another owner the builder
    # gets no digest for the image its template uses and refuses: no bundle is built.
    work, sha = _tagged_repo(tmp_path, with_builder=True)
    proc, outputs = _build(work, sha, image="ghcr.io/someone-else/novafabric")
    assert proc.returncode != 0
    assert "no digest given for ghcr.io/mskazemi/novafabric" in proc.stderr, proc.stderr
    assert outputs == {}


@needs_bash
@pytest.mark.parametrize(
    ("ref", "event", "attach_input", "built", "present", "expected", "smoke"),
    [
        ("refs/heads/main", "schedule", "", "true", "false", "true", "true"),
        ("refs/heads/main", "schedule", "", "true", "true", "false", "false"),
        ("refs/heads/main", "schedule", "", "false", "", "false", "false"),
        ("refs/heads/main", "schedule", "", "false", "false", "false", "false"),
        ("refs/heads/main", "workflow_dispatch", "false", "true", "false", "false", "true"),
        ("refs/heads/main", "workflow_dispatch", "true", "true", "false", "true", "true"),
        ("refs/heads/main", "workflow_dispatch", "true", "false", "", "false", "false"),
        ("refs/heads/feature", "workflow_dispatch", "true", "true", "false", "false", "true"),
        ("refs/heads/feature", "schedule", "", "true", "false", "false", "true"),
        ("refs/heads/feature", "workflow_dispatch", "false", "true", "true", "false", "false"),
    ],
)
def test_the_compose_bundle_is_attached_only_from_main_when_built_and_absent(
    tmp_path: Path,
    ref: str,
    event: str,
    attach_input: str,
    built: str,
    present: str,
    expected: str,
    smoke: str,
) -> None:
    # Every bundle not attached yet is deployed by compose-smoke, on any ref: a
    # manual check-only run proves a bundle deploys before anyone attaches it.
    proc, outputs = _run_step(
        tmp_path,
        _step("compose", "Decide whether to sign and attach the Compose bundle"),
        {
            "GITHUB_REF": ref,
            "EVENT_NAME": event,
            "INPUT_ATTACH": attach_input,
            "BUILT": built,
            "PRESENT": present,
        },
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"attach": expected, "smoke": smoke}


@needs_bash
@pytest.mark.parametrize(
    "assets",
    [
        "novafabric-compose-1.2.3.tar.gz",
        "novafabric-compose-1.2.3.tar.gz.sigstore.json",
        "novafabric-compose-1.2.3Xtar.gz\nnovafabric-compose-1.2.3.tar.gz.sigstore.json",
    ],
)
def test_only_one_of_the_two_bundle_assets_fails_with_the_recovery(
    tmp_path: Path, assets: str
) -> None:
    proc, outputs = _run_step(
        tmp_path,
        _step("compose", "Compare with the Compose bundle"),
        {"TAG": "v1.2.3", "FILE": "novafabric-compose-1.2.3.tar.gz"},
        _gh_stub(tmp_path, assets),
    )
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "interrupted upload" in proc.stdout
    assert outputs == {}


@needs_bash
def test_no_attached_bundle_means_not_present(tmp_path: Path) -> None:
    proc, outputs = _run_step(
        tmp_path,
        _step("compose", "Compare with the Compose bundle"),
        {"TAG": "v1.2.3", "FILE": "novafabric-compose-1.2.3.tar.gz"},
        _gh_stub(tmp_path, "release-manifest.json\nrelease-manifest.json.sigstore.json"),
    )
    assert proc.returncode == 0, proc.stderr
    assert outputs == {"present": "false"}


def test_the_compose_smoke_job_deploys_the_handed_on_bundle_with_no_token() -> None:
    jobs = _jobs()
    job = jobs["compose-smoke"]
    assert " ".join(str(job["if"]).split()) == (
        "github.repository == 'MSKazemi/novafabric' && needs.compose.outputs.smoke == 'true'"
    )
    steps = job["steps"]
    assert not any(str(s.get("uses", "")).startswith("actions/checkout") for s in steps), (
        "the smoke tool comes from the compose job's artifact, so this job needs no repository"
    )
    fetched = {s["with"]["name"] for s in steps if "download-artifact" in str(s.get("uses", ""))}
    assert fetched == {"compose-bundle", "compose-smoke-tool", "compose-previous-bundle"}
    run = _runs("compose-smoke")
    assert 'python3 -I tool/compose_bundle_smoke.py "bundle/$FILE"' in run
    assert "--sudo-chown" in run and "--keep" not in run
    # The compose job hands both on whenever a smoke is due, not only when attaching.
    for name in ("Keep the deployment smoke", "Keep the Compose bundle"):
        assert _step("compose", name)["if"] == "steps.decide.outputs.smoke == 'true'"
    assert _step("compose", "Keep the deployment smoke")["with"]["path"] == (
        "scripts/compose_bundle_smoke.py"
    )
    assert jobs["compose"]["outputs"]["smoke"] == "${{ steps.decide.outputs.smoke }}"


def test_nothing_signs_or_attaches_the_bundle_unless_the_smoke_passed() -> None:
    gate = (
        "needs.compose.result == 'success' && needs.compose-smoke.result == 'success'"
        " && needs.compose.outputs.attach"
    )
    text = WORKFLOW.read_text(encoding="utf-8")
    # sign: job if, fetch, refuse-changed env, check, sign env; attach: job if, env
    assert text.count(gate) == 7
    assert text.count("needs.compose.outputs.attach") == 7, "every use carries the smoke gate"


def test_attach_uploads_only_the_pairs_decided_and_in_one_call() -> None:
    attach = str(_step("attach", "Attach to the GitHub Release")["run"])
    assert 'gh release upload "$TAG" --repo "$GITHUB_REPOSITORY" "${files[@]}"' in attach
    assert '[ "$ATTACH_MANIFEST" = "true" ]' in attach
    assert '[ "$ATTACH_COMPOSE" = "true" ]' in attach
    sign = str(_step("sign", "Sign each asset")["run"])
    assert '[ "$SIGN_MANIFEST" = "true" ]' in sign and '[ "$SIGN_COMPOSE" = "true" ]' in sign


# --- The sign job checks the bundle bytes itself, without the tagged builder ---

VERSION_ = "1.2.3"
TOP = f"novafabric-compose-{VERSION_}"
OUR_REF = f"{IMAGE}:{VERSION_}@{IMAGE_DIGEST}"
PG_REF = "postgres:16-alpine@sha256:" + "cd" * 32


def _bundle(
    tmp_path: Path,
    compose: str,
    images: list[str],
    *,
    version: str = VERSION_,
    extra: dict[str, str] | None = None,
) -> Path:
    import io
    import tarfile

    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    path = out / f"{TOP}.tar.gz"
    files = {
        f"{TOP}/compose.yaml": compose,
        f"{TOP}/bundle.json": json.dumps({"version": version, "images": sorted(images)}),
        **(extra or {}),
    }
    with tarfile.open(path, "w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def _compose(*services: str) -> str:
    return "services:\n" + "".join(services)


def _svc(name: str, image_line: str) -> str:
    return f"  {name}:\n    {image_line}\n"


def _sign_check(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    proc, _ = _run_step(
        tmp_path,
        _step("sign", "Check what the Compose bundle deploys"),
        {
            "VERSION": VERSION_,
            "IMAGE": IMAGE,
            "IMAGE_DIGEST": IMAGE_DIGEST,
            "COMPOSE_FILE": f"{TOP}.tar.gz",
        },
    )
    return proc


@needs_bash
@pytest.mark.parametrize("recorded", ["right", "replaced", "missing"])
def test_the_sign_job_signs_only_the_manifest_the_check_job_made(
    tmp_path: Path, recorded: str
) -> None:
    """A later job runs the release and could replace the artifact."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "release-manifest.json").write_bytes(b"{}")
    digest = {
        "right": hashlib.sha256(b"{}").hexdigest(),
        "replaced": hashlib.sha256(b"other").hexdigest(),
        "missing": "",
    }[recorded]
    proc, _ = _run_step(
        tmp_path,
        _step("sign", "Refuse a file that changed"),
        {
            "SIGN_MANIFEST": "true",
            "SIGN_COMPOSE": "false",
            "MANIFEST_SHA256": digest,
            "COMPOSE_SHA256": "",
            "COMPOSE_FILE": "",
        },
    )
    assert (proc.returncode == 0) == (recorded == "right"), proc.stderr


@needs_bash
def test_the_sign_job_accepts_a_bundle_that_deploys_exactly_the_checked_image(
    tmp_path: Path,
) -> None:
    _bundle(
        tmp_path,
        _compose(_svc("postgres", f"image: {PG_REF}"), _svc("nova", f"image: {OUR_REF}")),
        [PG_REF, OUR_REF],
    )
    proc = _sign_check(tmp_path)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@needs_bash
@pytest.mark.parametrize(
    ("services", "images", "message"),
    [
        # A line the builder's regex skipped: unpinned and missing from bundle.json.
        (
            [_svc("nova", f"image: {OUR_REF}"), _svc("worker", f"image: {IMAGE}:{VERSION_} # worker")],
            [OUR_REF],
            "image line not in the form",
        ),
        ([_svc("nova", f'"image": {OUR_REF}')], [OUR_REF], "image line not in the form"),
        ([_svc("nova", f"image: {IMAGE}:{VERSION_}")], [OUR_REF], "is not pinned"),
        (
            [_svc("nova", f"image: {IMAGE}:latest@{IMAGE_DIGEST}")],
            [f"{IMAGE}:latest@{IMAGE_DIGEST}"],
            "is not pinned",
        ),
        (
            [_svc("nova", f"image: {OUR_REF}"), _svc("postgres", f"image: {PG_REF}")],
            [OUR_REF],
            "bundle.json lists",
        ),
        (
            [_svc("nova", f"image: {IMAGE}:{VERSION_}@sha256:{'ef' * 32}")],
            [f"{IMAGE}:{VERSION_}@sha256:{'ef' * 32}"],
            "expected",
        ),
        (
            [_svc("nova", f"image: {IMAGE}:9.9.9@{IMAGE_DIGEST}")],
            [f"{IMAGE}:9.9.9@{IMAGE_DIGEST}"],
            "expected",
        ),
        (
            [_svc("nova", f"image: {OUR_REF}"), _svc("other", f"image: {IMAGE}:9.9.9@{IMAGE_DIGEST}")],
            [OUR_REF, f"{IMAGE}:9.9.9@{IMAGE_DIGEST}"],
            "expected",
        ),
        ([_svc("postgres", f"image: {PG_REF}")], [PG_REF], "expected"),
    ],
)
def test_the_sign_job_refuses_a_bundle_that_deploys_anything_else(
    tmp_path: Path, services: list[str], images: list[str], message: str
) -> None:
    _bundle(tmp_path, _compose(*services), images)
    proc = _sign_check(tmp_path)
    assert proc.returncode != 0, proc.stdout
    assert message in proc.stderr, proc.stderr


@needs_bash
@pytest.mark.parametrize(
    "line",
    [
        "build: https://github.com/someone/repo.git",
        "build:",
        "pull_policy: build",
        "extends: { file: other.yaml, service: x }",
        '"\\x69mage": ghcr.io/evil/x:1',
        "{ image: ghcr.io/evil/x:1 }",
    ],
)
def test_the_sign_job_refuses_compose_keys_that_build_fetch_or_hide_an_image(
    tmp_path: Path, line: str
) -> None:
    _bundle(tmp_path, _compose(_svc("nova", f"image: {OUR_REF}\n    {line}")), [OUR_REF])
    proc = _sign_check(tmp_path)
    assert proc.returncode != 0, proc.stdout
    assert "compose.yaml:" in proc.stderr, proc.stderr


@needs_bash
def test_the_sign_job_refuses_a_top_level_include(tmp_path: Path) -> None:
    compose = "include:\n  - oci://ghcr.io/evil/x:1\n" + _compose(_svc("nova", f"image: {OUR_REF}"))
    _bundle(tmp_path, compose, [OUR_REF])
    proc = _sign_check(tmp_path)
    assert proc.returncode != 0
    assert "not allowed in a release bundle" in proc.stderr


@needs_bash
def test_the_sign_job_ignores_comment_lines(tmp_path: Path) -> None:
    compose = "# e.g. {image: x} or build: .\n" + _compose(_svc("nova", f"image: {OUR_REF}"))
    _bundle(tmp_path, compose, [OUR_REF])
    proc = _sign_check(tmp_path)
    assert proc.returncode == 0, proc.stderr


@needs_bash
def test_the_sign_job_refuses_a_bundle_for_another_version(tmp_path: Path) -> None:
    _bundle(tmp_path, _compose(_svc("nova", f"image: {OUR_REF}")), [OUR_REF], version="1.2.2")
    proc = _sign_check(tmp_path)
    assert proc.returncode != 0
    assert "bundle.json version" in proc.stderr


@needs_bash
def test_the_sign_job_refuses_members_outside_the_bundle_directory(tmp_path: Path) -> None:
    _bundle(
        tmp_path,
        _compose(_svc("nova", f"image: {OUR_REF}")),
        [OUR_REF],
        extra={"../evil.sh": "echo hi"},
    )
    proc = _sign_check(tmp_path)
    assert proc.returncode != 0
    assert "members outside" in proc.stderr


# --- The sign and attach steps act only on the pairs decided ---


def _stub(bin_dir: Path, name: str, body: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    tool = bin_dir / name
    tool.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)


@needs_bash
@pytest.mark.parametrize(
    ("manifest", "compose", "expected"),
    [
        ("true", "true", ["release-manifest.json", f"{TOP}.tar.gz"]),
        ("true", "false", ["release-manifest.json"]),
        ("false", "true", [f"{TOP}.tar.gz"]),
    ],
)
def test_the_sign_step_signs_exactly_the_decided_assets(
    tmp_path: Path, manifest: str, compose: str, expected: list[str]
) -> None:
    log = tmp_path / "cosign.log"
    bin_dir = tmp_path / "bin"
    _stub(bin_dir, "cosign", f'echo "$1 $3" >> "{log}"\n')
    proc, _ = _run_step(
        tmp_path,
        _step("sign", "Sign each asset"),
        {
            "SIGN_MANIFEST": manifest,
            "SIGN_COMPOSE": compose,
            "COMPOSE_FILE": f"{TOP}.tar.gz",
            "OIDC_ISSUER": _doc()["env"]["OIDC_ISSUER"],
        },
        bin_dir,
    )
    assert proc.returncode == 0, proc.stderr
    signed = [line.split()[1] for line in log.read_text().splitlines() if line.startswith("sign-blob")]
    assert signed == [f"out/{name}" for name in expected]


@needs_bash
@pytest.mark.parametrize(
    ("manifest", "compose", "expected"),
    [
        (
            "true",
            "true",
            [
                "out/release-manifest.json",
                "out/release-manifest.json.sigstore.json",
                f"out/{TOP}.tar.gz",
                f"out/{TOP}.tar.gz.sigstore.json",
            ],
        ),
        ("true", "false", ["out/release-manifest.json", "out/release-manifest.json.sigstore.json"]),
        ("false", "true", [f"out/{TOP}.tar.gz", f"out/{TOP}.tar.gz.sigstore.json"]),
    ],
)
def test_the_attach_step_uploads_exactly_the_decided_pairs_in_one_call(
    tmp_path: Path, manifest: str, compose: str, expected: list[str]
) -> None:
    log = tmp_path / "gh.log"
    bin_dir = tmp_path / "bin"
    _stub(bin_dir, "gh", f'printf "%s\\n" "$*" >> "{log}"\n')
    proc, _ = _run_step(
        tmp_path,
        _step("attach", "Attach to the GitHub Release"),
        {
            "TAG": "v1.2.3",
            "ATTACH_MANIFEST": manifest,
            "ATTACH_COMPOSE": compose,
            "COMPOSE_FILE": f"{TOP}.tar.gz",
        },
        bin_dir,
    )
    assert proc.returncode == 0, proc.stderr
    calls = log.read_text().splitlines()
    assert calls == ["release upload v1.2.3 --repo MSKazemi/novafabric " + " ".join(expected)]



# --- An attached bundle must verify and equal the rebuild ---


def _attached_compare(
    tmp_path: Path, published: bytes, rebuilt: bytes, cosign_rc: int = 0
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    name = f"{TOP}.tar.gz"
    (tmp_path / "compose").mkdir()
    (tmp_path / "compose" / name).write_bytes(rebuilt)
    src = tmp_path / "src"
    src.mkdir()
    (src / name).write_bytes(published)
    (src / f"{name}.sigstore.json").write_text("{}", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    _stub(
        bin_dir,
        "gh",
        'case "$2" in\n'
        f'  view) printf "%s\\n%s\\n" "{name}" "{name}.sigstore.json" ;;\n'
        f'  download) cp "{src}/{name}" "{src}/{name}.sigstore.json" "$7/" ;;\n'
        "esac\n",
    )
    _stub(bin_dir, "cosign", f'echo "cosign $1" >&2\nexit {cosign_rc}\n')
    return _run_step(
        tmp_path,
        _step("compose", "Compare with the Compose bundle"),
        {"TAG": "v1.2.3", "FILE": name, "OIDC_ISSUER": _doc()["env"]["OIDC_ISSUER"]},
        bin_dir,
    )


def _gz(payload: bytes) -> bytes:
    import gzip

    return gzip.compress(payload, mtime=0)


@needs_bash
def test_an_attached_bundle_that_equals_the_rebuild_is_present(tmp_path: Path) -> None:
    # Different gzip streams of the same archive still compare equal.
    import gzip

    proc, outputs = _attached_compare(
        tmp_path, gzip.compress(b"tar-bytes", compresslevel=1, mtime=0), _gz(b"tar-bytes")
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert outputs == {"present": "true"}


@needs_bash
def test_an_attached_bundle_that_differs_from_the_rebuild_fails(tmp_path: Path) -> None:
    proc, outputs = _attached_compare(tmp_path, _gz(b"other-bytes"), _gz(b"tar-bytes"))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "is not the bundle the tag and the published image digest rebuild" in proc.stdout
    assert outputs == {}


@needs_bash
def test_an_attached_bundle_with_trailing_garbage_fails(tmp_path: Path) -> None:
    proc, outputs = _attached_compare(tmp_path, _gz(b"tar-bytes") + b"junk", _gz(b"tar-bytes"))
    assert proc.returncode != 0, (proc.stdout, proc.stderr)
    assert "trailing garbage" in proc.stderr, proc.stderr
    assert outputs == {}


@needs_bash
def test_an_attached_bundle_whose_signature_fails_is_refused(tmp_path: Path) -> None:
    proc, outputs = _attached_compare(tmp_path, _gz(b"tar-bytes"), _gz(b"tar-bytes"), cosign_rc=1)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "cosign verify-blob" in proc.stderr, proc.stderr
    assert "gzip" not in proc.stderr
    assert outputs == {}



# --- The upgrade smoke from the previous release's signed bundle ---------------


def test_the_upgrade_smoke_runs_after_the_deployment_smoke_from_the_handed_on_bundle() -> None:
    jobs = _jobs()
    assert jobs["compose"]["outputs"]["previous"] == "${{ steps.previous.outputs.previous }}"
    fetch = _step("compose", "Fetch the previous release's signed Compose bundle")
    assert fetch["if"] == "steps.decide.outputs.smoke == 'true'"
    keep = _step("compose", "Keep the previous release's bundle")
    assert keep["if"] == "steps.previous.outputs.previous != ''"
    assert keep["with"]["name"] == "compose-previous-bundle"
    names = [s.get("name", "") for s in jobs["compose-smoke"]["steps"]]
    deploy = names.index("Deploy the bundle and check it end to end")
    upgrade = names.index("Upgrade from the previous release's bundle and roll back")
    assert deploy < upgrade, "the deployment smoke cleans the host the upgrade smoke needs"
    step = _step("compose-smoke", "Upgrade from the previous release's bundle")
    assert step["if"] == "needs.compose.outputs.previous != ''"
    run = str(step["run"])
    assert '--upgrade-from "previous/$PREVIOUS"' in run and "--sudo-chown" in run
    assert "--keep" not in run
    # sign and attach need compose-smoke, so a failed upgrade blocks the bundle too
    for job in ("sign", "attach"):
        assert "compose-smoke" in _needs(jobs[job])


def _previous(
    tmp_path: Path, version: str, releases: dict[str, list[str]], cosign_rc: int = 0
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[str]]:
    """Run the fetch step against a stub ``gh`` holding ``releases`` (tag -> asset names)."""
    log = tmp_path / "calls.log"
    store = tmp_path / "store"
    store.mkdir()
    views = []
    for tag, assets in releases.items():
        (store / f"{tag}.assets").write_text("".join(a + "\n" for a in assets), encoding="utf-8")
        for asset in assets:
            (store / asset).write_text(f"{tag} {asset}", encoding="utf-8")
        views.append(tag)
    bin_dir = tmp_path / "bin"
    _stub(
        bin_dir,
        "gh",
        f'echo "gh $*" >> "{log}"\n'
        'case "$2" in\n'
        f'  list) printf "%s\\n" {" ".join(releases)} ;;\n'
        f'  view) cat "{store}/$3.assets" ;;\n'
        f'  download) cp "{store}/$9" "{store}/${{11}}" "$7/" ;;\n'
        "esac\n",
    )
    _stub(bin_dir, "cosign", f'echo "cosign $*" >> "{log}"\nexit {cosign_rc}\n')
    proc, outputs = _run_step(
        tmp_path,
        _step("compose", "Fetch the previous release's signed Compose bundle"),
        {"VERSION": version, "OIDC_ISSUER": _doc()["env"]["OIDC_ISSUER"]},
        bin_dir,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return proc, outputs, calls


def _pair(version: str) -> list[str]:
    name = f"novafabric-compose-{version}.tar.gz"
    return [name, f"{name}.sigstore.json", "release-manifest.json"]


@needs_bash
def test_the_newest_earlier_signed_bundle_is_fetched_and_verified(tmp_path: Path) -> None:
    proc, outputs, calls = _previous(tmp_path, "0.112.0", {
        "v0.113.0": _pair("0.113.0"),  # newer: never an upgrade source
        "v0.112.0": _pair("0.112.0"),  # this release
        "v0.111.0-rc1": _pair("0.111.0-rc1"),  # not a plain release
        "v0.111.0": _pair("0.111.0"),
        "v0.110.0": _pair("0.110.0"),
    })
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert outputs["previous"] == "novafabric-compose-0.111.0.tar.gz"
    assert (tmp_path / "previous" / "novafabric-compose-0.111.0.tar.gz").is_file()
    cosign = [c for c in calls if c.startswith("cosign")]
    assert len(cosign) == 1
    assert "verify-blob previous/novafabric-compose-0.111.0.tar.gz" in cosign[0]
    assert (
        "--certificate-identity https://github.com/MSKazemi/novafabric/.github/workflows/"
        "verify-release.yml@refs/heads/main" in cosign[0]
    )
    assert "--certificate-oidc-issuer https://token.actions.githubusercontent.com" in cosign[0]
    assert not any("view v0.113.0" in c or "view v0.111.0-rc1" in c for c in calls)


@needs_bash
def test_a_release_without_a_complete_signed_pair_is_skipped(tmp_path: Path) -> None:
    proc, outputs, _ = _previous(tmp_path, "0.112.0", {
        "v0.112.0": _pair("0.112.0"),
        "v0.111.0": ["novafabric-compose-0.111.0.tar.gz"],  # an interrupted upload
        "v0.110.0": _pair("0.110.0"),
    })
    assert proc.returncode == 0, proc.stderr
    assert outputs["previous"] == "novafabric-compose-0.110.0.tar.gz"
    assert "::warning::v0.111.0 carries no complete signed Compose bundle pair" in proc.stdout


@needs_bash
@pytest.mark.parametrize("version", ["0.110.0", "0.111.0"])
def test_no_earlier_bundle_means_no_upgrade_smoke(tmp_path: Path, version: str) -> None:
    proc, outputs, calls = _previous(tmp_path, version, {
        "v0.111.0": ["release-manifest.json"],
        "v0.110.0": _pair("0.110.0") if version == "0.110.0" else ["release-manifest.json"],
        "v0.109.0": _pair("0.109.0"),  # before the first release with a bundle: never used
    })
    assert proc.returncode == 0, proc.stderr
    assert outputs["previous"] == ""
    # expected for the first release with a bundle; a later one is warned about
    assert ("::warning::" in proc.stdout) == (version != "0.110.0")
    assert not any("view v0.109.0" in c for c in calls)
    assert not any(c.startswith("cosign") for c in calls)


@needs_bash
def test_a_previous_bundle_whose_signature_fails_fails_the_run(tmp_path: Path) -> None:
    proc, outputs, _ = _previous(
        tmp_path, "0.111.0", {"v0.111.0": _pair("0.111.0"), "v0.110.0": _pair("0.110.0")},
        cosign_rc=1,
    )
    assert proc.returncode != 0
    assert "previous" not in outputs
    assert "::error::novafabric-compose-0.110.0.tar.gz on v0.110.0 does not verify" in proc.stdout
    assert "a maintainer replaces or deletes that pair" in proc.stdout


@needs_bash
def test_versions_are_ordered_numerically_not_as_text(tmp_path: Path) -> None:
    # 0.110.10 is newer than 0.110.9; as text it sorts before it
    proc, outputs, _ = _previous(tmp_path, "0.110.11", {
        "v0.110.11": _pair("0.110.11"),
        "v0.110.10": _pair("0.110.10"),
        "v0.110.9": _pair("0.110.9"),
    })
    assert proc.returncode == 0, proc.stderr
    assert outputs["previous"] == "novafabric-compose-0.110.10.tar.gz"
    second = tmp_path / "second"
    second.mkdir()
    proc, outputs, _ = _previous(second, "0.110.10", {
        "v0.110.10": _pair("0.110.10"),
        "v0.110.9": _pair("0.110.9"),
    })
    assert proc.returncode == 0, proc.stderr
    assert outputs["previous"] == "novafabric-compose-0.110.9.tar.gz"


def test_no_run_script_interpolates_an_expression() -> None:
    # every value reaches a script through env:, never by ${{ }} text substitution
    for name, job in _jobs().items():
        for step in job.get("steps", []):
            assert "${{" not in str(step.get("run", "")), (name, step.get("name"))


def test_the_manifest_records_the_chart_digest_helm_pull_printed() -> None:
    step = _step("check", "Write and check the release manifest")
    assert step["env"]["CHART"] == "${{ steps.release.outputs.chart }}"
    assert step["env"]["CHART_DIGEST"] == "${{ steps.chart.outputs.digest }}"
    assert '--chart "$CHART@$CHART_DIGEST"' in step["run"]


def _attached_comparison() -> str:
    run = str(_step("check", "Compare with the manifest already attached")["run"])
    match = re.search(r"<<'PY'\n(?P<code>.*?)\nPY\n", run, re.DOTALL)
    assert match, "the attached-manifest comparison moved; update this test"
    return match.group("code")


_CHART = {"repository": "ghcr.io/o/charts/novafabric", "version": "1.2.3", "digest": "sha256:" + "c" * 64}
_V1 = {"version": "1.2.3", "source": {"git_sha": "a" * 40}, "images": []}


@pytest.mark.parametrize(
    ("attached", "now", "ok", "message"),
    [
        (_V1, {**_V1, "charts": [_CHART]}, True, ""),  # v0.110.0: v1 attached, v2 now
        ({**_V1, "charts": [_CHART]}, {**_V1, "charts": [_CHART]}, True, ""),
        (
            {**_V1, "charts": [_CHART]},
            {**_V1, "charts": [{**_CHART, "digest": "sha256:" + "d" * 64}]},
            False,
            "charts: attached",
        ),
        ({**_V1, "charts": [_CHART]}, _V1, False, "charts: attached"),  # chart dropped
        (_V1, {**_V1, "images": [{"repository": "r/x", "digest": "sha256:" + "e" * 64}]}, False, "images: attached"),
    ],
)
def test_the_attached_manifest_comparison(
    tmp_path: Path, attached: dict[str, Any], now: dict[str, Any], ok: bool, message: str
) -> None:
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    old.write_text(json.dumps(attached), encoding="utf-8")
    new.write_text(json.dumps(now), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-I", "-c", _attached_comparison(), str(old), str(new)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (proc.returncode == 0) is ok, proc.stderr
    assert message in proc.stderr
    assert "Traceback" not in proc.stderr


# One tamper test per field of a signed manifest that the offline ``verify`` cannot see: a valid
# value swapped for another valid one (version, source, image, chart). Only this comparison with
# the manifest already attached catches it. Artifact name, size and hash are held by
# tests/test_release_manifest.py (a changed file, a missing file, an extra file).
_FULL = {
    "version": "1.2.3",
    "source": {"git_sha": "a" * 40, "tag": "v1.2.3"},
    "images": [{"repository": "ghcr.io/o/novafabric", "digest": "sha256:" + "e" * 64}],
    "charts": [_CHART],
}


def _tampered(field: str) -> dict[str, Any]:
    now = json.loads(json.dumps(_FULL))
    if field == "version":
        now["version"] = "1.2.4"
    elif field == "source.git_sha":
        now["source"]["git_sha"] = "b" * 40
    elif field == "source.tag":
        now["source"]["tag"] = "v1.2.4"
    elif field == "source.tag dropped":
        del now["source"]["tag"]
    elif field == "images[0].repository":
        now["images"][0]["repository"] = "ghcr.io/other/novafabric"
    elif field == "images[0].digest":
        now["images"][0]["digest"] = "sha256:" + "f" * 64
    elif field == "images dropped":
        now["images"] = []
    elif field == "charts[0].repository":
        now["charts"][0]["repository"] = "ghcr.io/other/charts/novafabric"
    elif field == "charts[0].version":
        now["charts"][0]["version"] = "1.2.4"
    elif field == "charts[0].digest":
        now["charts"][0]["digest"] = "sha256:" + "d" * 64
    elif field == "charts dropped":
        del now["charts"]
    else:  # pragma: no cover - a typo in the table below
        raise AssertionError(field)
    return now


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("version", "version: attached"),
        ("source.git_sha", "source: attached"),
        ("source.tag", "source: attached"),
        ("source.tag dropped", "source: attached"),
        ("images[0].repository", "images: attached"),
        ("images[0].digest", "images: attached"),
        ("images dropped", "images: attached"),
        ("charts[0].repository", "charts: attached"),
        ("charts[0].version", "charts: attached"),
        ("charts[0].digest", "charts: attached"),
        ("charts dropped", "charts: attached"),
    ],
)
def test_a_channel_that_now_serves_another_value_than_the_attached_manifest_fails(
    tmp_path: Path, field: str, message: str
) -> None:
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    old.write_text(json.dumps(_FULL), encoding="utf-8")
    new.write_text(json.dumps(_tampered(field)), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-I", "-c", _attached_comparison(), str(old), str(new)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode != 0
    assert message in proc.stderr
    assert "Traceback" not in proc.stderr


def test_the_untouched_full_manifest_still_matches_itself(tmp_path: Path) -> None:
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    for path in (old, new):
        path.write_text(json.dumps(_FULL), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-I", "-c", _attached_comparison(), str(old), str(new)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


IMAGE_NAME = "ghcr.io/mskazemi/novafabric"
CHECKED = "sha256:" + "c" * 64
MOVED = "sha256:" + "d" * 64


def _chart_image_check(
    tmp_path: Path,
    refs: list[str],
    docker: str = f"echo '{{\"digest\": \"{CHECKED}\"}}'",
    extra: str = "",
) -> subprocess.CompletedProcess[str]:
    """The chart step's image check, against a rendered chart and a stub ``docker``."""
    run = str(_step("check", "Chart - pull")["run"])
    match = re.search(r"<<'PY'\n(?P<code>.*?)\nPY\n", run, re.DOTALL)
    assert match, "the chart image check moved; update this test"
    rendered = tmp_path / "rendered.yaml"
    text = "".join(f"          image: {ref}\n" for ref in refs) + extra
    rendered.write_text(text, encoding="utf-8")
    stub = tmp_path / "docker"
    stub.write_text(f"#!/bin/sh\n{docker}\n", encoding="utf-8")
    stub.chmod(0o755)
    return subprocess.run(
        [sys.executable, "-I", "-c", match.group("code"), IMAGE_NAME, "1.2.3", str(rendered), CHECKED],
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@needs_bash
@pytest.mark.parametrize(
    "ref",
    [f"{IMAGE_NAME}:1.2.3", f"{IMAGE_NAME}:1.2.3@{CHECKED}", f"{IMAGE_NAME}@{CHECKED}"],
)
def test_the_chart_image_is_the_checked_digest(tmp_path: Path, ref: str) -> None:
    proc = _chart_image_check(tmp_path, [ref, "postgres:16-alpine"])
    assert proc.returncode == 0, proc.stderr
    assert CHECKED in proc.stdout


@needs_bash
@pytest.mark.parametrize(
    ("refs", "docker"),
    [
        ([f"{IMAGE_NAME}:1.2.3"], f"echo '{{\"digest\": \"{MOVED}\"}}'"),
        ([f"{IMAGE_NAME}:1.2.3@{MOVED}"], "exit 0"),
        ([f"{IMAGE_NAME}@{MOVED}"], "exit 0"),
        ([f"{IMAGE_NAME}:1.2.2@{CHECKED}"], "exit 0"),
        ([f"{IMAGE_NAME}:latest"], f"echo '{{\"digest\": \"{CHECKED}\"}}'"),
        ([f"{IMAGE_NAME}:1.2.3"], "exit 1"),
        ([f"{IMAGE_NAME}:1.2.3"], "echo not-json"),
        ([f"{IMAGE_NAME}:1.2.3"], "echo '{}'"),
        (["postgres:16-alpine"], "exit 0"),
    ],
    ids=[
        "tag-moved",
        "other-pin",
        "other-pin-no-tag",
        "other-version",
        "latest",
        "registry-error",
        "unreadable",
        "no-digest",
        "not-our-image",
    ],
)
def test_a_chart_image_that_is_not_the_checked_digest_fails(
    tmp_path: Path, refs: list[str], docker: str
) -> None:
    proc = _chart_image_check(tmp_path, refs, docker)
    assert proc.returncode != 0, proc.stdout


@needs_bash
@pytest.mark.parametrize(
    "line",
    [
        f"          image: '{IMAGE_NAME}@{MOVED}'",
        f"          image: {IMAGE_NAME}@{MOVED} # pinned",
        f'        - {{name: extra, image: "{IMAGE_NAME}@{MOVED}"}}',
        f'          "image": {IMAGE_NAME}@{MOVED}',
        f"          image : {IMAGE_NAME}@{MOVED}",
        f"          image: >-\n            {IMAGE_NAME}@{MOVED}",
        "          image:",
    ],
    ids=[
        "single-quoted",
        "trailing-comment",
        "flow-mapping",
        "quoted-key",
        "space-before-colon",
        "block-scalar",
        "empty",
    ],
)
def test_an_image_line_the_check_cannot_read_fails(tmp_path: Path, line: str) -> None:
    """Beside one good reference: an unread line must not pass as another image."""
    proc = _chart_image_check(tmp_path, [f"{IMAGE_NAME}@{CHECKED}"], extra=f"{line}\n")
    assert proc.returncode != 0, proc.stdout
    assert "cannot read the image line" in proc.stderr
    assert "Traceback" not in proc.stderr


@needs_bash
def test_the_forms_the_chart_renders_are_read(tmp_path: Path) -> None:
    extra = (
        "# image: a comment\n"
        "          imagePullPolicy: IfNotPresent\n"
        f'        - image: "{IMAGE_NAME}@{CHECKED}"\n'
        '          image: "postgres:16-alpine"\n'
    )
    proc = _chart_image_check(tmp_path, [f'"{IMAGE_NAME}:1.2.3"'], extra=extra)
    assert proc.returncode == 0, proc.stderr
    assert "postgres:16-alpine" in proc.stdout


def test_the_chart_step_gives_the_check_the_digest_the_image_step_verified() -> None:
    step = _step("check", "Chart - pull")
    assert step["env"]["IMAGE_DIGEST"] == "${{ steps.image.outputs.digest }}"
    assert 'python3 - "$IMAGE" "$VERSION" rendered.yaml "$IMAGE_DIGEST"' in str(step["run"])
