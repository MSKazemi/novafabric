"""Release builds stamp ``build_sha`` into the wheel, the image and the chart.

A release candidate and the release cut from it carry the same version, so each artifact
must say which commit it was built from, and a release workflow must fail when one says
``unknown``. This file covers:

* the build hook (``scripts/build_stamp_hook.py``): which commit it stamps, and when it
  refuses to build;
* the gate (``scripts/check_build_stamp.py``) on a wheel, ``nova --version`` output and a
  packaged chart: ``unknown``, no stamp and the wrong commit all fail;
* that the release workflows, the Dockerfile and the chart actually use them.

Not covered here (needs a runner): building the real wheel and image, and rendering the
chart with Helm.
"""

from __future__ import annotations

import importlib.util
import io
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = _load("build_stamp_hook")
check = _load("check_build_stamp")


# ---- the build hook ----------------------------------------------------------------


def test_the_environment_commit_is_stamped(tmp_path: Path) -> None:
    assert hook.resolve_build_sha({"NOVA_BUILD_SHA": f" {SHA}\n"}, tmp_path) == SHA


@pytest.mark.parametrize("bad", ["unknown", "HEAD", "abc", SHA.upper(), SHA + "0", "zz" * 8])
def test_an_invalid_environment_commit_fails_the_build(tmp_path: Path, bad: str) -> None:
    with pytest.raises(hook.BuildStampError):
        hook.resolve_build_sha({"NOVA_BUILD_SHA": bad}, tmp_path)


def test_no_commit_means_no_stamp_unless_one_is_required(tmp_path: Path) -> None:
    # tmp_path is no git work tree, so there is nothing to ask.
    assert hook.resolve_build_sha({}, tmp_path) is None
    with pytest.raises(hook.BuildStampError, match="NOVA_REQUIRE_BUILD_SHA"):
        hook.resolve_build_sha({"NOVA_REQUIRE_BUILD_SHA": "1"}, tmp_path)


def test_the_stamp_is_a_module_that_names_the_commit() -> None:
    namespace: dict[str, Any] = {}
    exec(hook.render_stamp(SHA), namespace)  # noqa: S102 - our own rendered text
    assert namespace["BUILD_SHA"] == SHA
    with pytest.raises(hook.BuildStampError):
        hook.render_stamp("unknown")


def test_pyproject_wires_the_hook_to_the_wheel_only() -> None:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    targets = data["tool"]["hatch"]["build"]["targets"]
    assert targets["wheel"]["hooks"]["custom"]["path"] == "scripts/build_stamp_hook.py"
    assert "hooks" not in targets["sdist"]
    # A source checkout never holds a stamp: it would report a stale commit.
    assert not (REPO / "src" / "novafabric" / "_build_info.py").exists()


# ---- the gate ----------------------------------------------------------------------


def _wheel(path: Path, stamp: str | None) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("novafabric/__init__.py", "")
        if stamp is not None:
            z.writestr("novafabric/_build_info.py", stamp)
    return path


def test_a_stamped_wheel_passes(tmp_path: Path) -> None:
    wheel = _wheel(tmp_path / "n.whl", hook.render_stamp(SHA))
    assert check.check_wheel(wheel, SHA) == SHA
    assert check.check_wheel(wheel, None) == SHA
    assert check.main(["wheel", str(wheel), "--sha", SHA]) == 0


@pytest.mark.parametrize(
    "stamp",
    [None, 'BUILD_SHA = "unknown"\n', 'BUILD_SHA = ""\n', "x = 1\n", f'BUILD_SHA = "{OTHER}"\n'],
    ids=["no-stamp", "unknown", "empty", "no-assignment", "other-commit"],
)
def test_a_wheel_that_would_report_unknown_or_the_wrong_commit_fails(
    tmp_path: Path, stamp: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel = _wheel(tmp_path / "n.whl", stamp)
    assert check.main(["wheel", str(wheel), "--sha", SHA]) == 1
    assert "::error::" in capsys.readouterr().err


def test_an_unreadable_wheel_fails(tmp_path: Path) -> None:
    bad = tmp_path / "n.whl"
    bad.write_text("not a zip")
    assert check.main(["wheel", str(bad), "--sha", SHA]) == 1
    assert check.main(["wheel", str(tmp_path / "missing.whl"), "--sha", SHA]) == 1


@pytest.mark.parametrize(
    "argv", [["wheel", "n.whl"], ["chart", "n.tgz"], ["version-output", "--text", "x"]]
)
def test_the_gate_refuses_to_run_without_a_commit_to_require(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        check.main(argv)
    assert stopped.value.code == 2
    assert "--sha" in capsys.readouterr().err


def test_the_wheel_stamp_is_read_as_text_never_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    evil = f'import pathlib\npathlib.Path({str(marker)!r}).write_text("x")\nBUILD_SHA = "{SHA}"\n'
    check.check_wheel(_wheel(tmp_path / "n.whl", evil), SHA)
    assert not marker.exists()


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        (f"novafabric 0.114.0 (build {SHA})", True),
        (f"novafabric 0.114.0 (build {SHA})\n", True),
        # A source checkout's git commit is not a release build, whichever commit it names.
        (f"novafabric 0.114.0 (git {SHA}, not a release build)", False),
        ("novafabric 0.114.0 (build unknown)", False),
        ("novafabric 0.114.0", False),  # a build that predates stamping
        (f"novafabric 0.114.0 (build {OTHER})", False),
        (f"novafabric 0.113.0 (build {SHA})", False),
        ("", False),
    ],
)
def test_version_output_must_name_the_commit(text: str, ok: bool) -> None:
    argv = ["version-output", "--text", text, "--sha", SHA, "--version", "0.114.0"]
    assert (check.main(argv) == 0) is ok


def test_the_git_form_is_refused_with_its_own_reason(capsys: pytest.CaptureFixture[str]) -> None:
    text = f"novafabric 0.114.0 (git {SHA}, not a release build)"
    assert check.main(["version-output", "--text", text, "--sha", SHA]) == 1
    assert "not a release build" in capsys.readouterr().err


def _chart_text(sha: str | None) -> str:
    base = 'apiVersion: v2\nname: novafabric\nversion: 0.114.0\nappVersion: "0.114.0"\n'
    if sha is None:
        return base
    return base + f'annotations:\n  novafabric.ai/build-sha: "{sha}"\nkeywords:\n  - x\n'


def _chart_tgz(path: Path, chart_yaml: str) -> Path:
    data = chart_yaml.encode()
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("novafabric/Chart.yaml")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return path


def test_stamping_a_chart_replaces_unknown_and_nothing_else() -> None:
    before = _chart_text("unknown")
    after = check.stamp_chart_text(before, SHA)
    assert after == before.replace('"unknown"', f'"{SHA}"')
    assert check.chart_annotation(after) == SHA


def test_stamping_refuses_a_chart_without_exactly_one_annotation_or_a_bad_commit() -> None:
    with pytest.raises(check.StampError):
        check.stamp_chart_text(_chart_text(None), SHA)
    with pytest.raises(check.StampError):
        check.stamp_chart_text(_chart_text("unknown"), "unknown")


def test_a_packaged_chart_must_carry_the_commit(tmp_path: Path) -> None:
    good = _chart_tgz(tmp_path / "good.tgz", _chart_text(SHA))
    assert check.main(["chart", str(good), "--sha", SHA]) == 0
    for name, text in {
        "unknown": _chart_text("unknown"),
        "none": _chart_text(None),
        "other": _chart_text(OTHER),
    }.items():
        assert check.main(["chart", str(_chart_tgz(tmp_path / f"{name}.tgz", text)), "--sha", SHA]) == 1


def test_the_stamp_chart_command_edits_the_file(tmp_path: Path) -> None:
    chart = tmp_path / "Chart.yaml"
    chart.write_text(_chart_text("unknown"), encoding="utf-8")
    assert check.main(["stamp-chart", str(chart), "--sha", SHA]) == 0
    assert check.chart_annotation(chart.read_text(encoding="utf-8")) == SHA


def test_the_committed_chart_is_unstamped_and_stamping_it_works() -> None:
    text = (REPO / "deploy/helm/novafabric/Chart.yaml").read_text(encoding="utf-8")
    assert check.chart_annotation(text) == "unknown"
    assert check.chart_annotation(check.stamp_chart_text(text, SHA)) == SHA
    meta = yaml.safe_load(text)
    assert meta["annotations"] == {"novafabric.ai/build-sha": "unknown"}


def test_the_deployment_shows_the_chart_commit() -> None:
    text = (REPO / "deploy/helm/novafabric/templates/deployment.yaml").read_text(encoding="utf-8")
    assert 'index .Chart.Annotations "novafabric.ai/build-sha"' in text
    assert '| default "unknown"' in text


# ---- the release workflows and the image use them ----------------------------------


def _workflow(name: str) -> dict[str, Any]:
    doc = yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def _steps(name: str, job: str) -> list[dict[str, Any]]:
    steps = _workflow(name)["jobs"][job]["steps"]
    assert isinstance(steps, list)
    return steps


def _step(name: str, job: str, start: str) -> dict[str, Any]:
    found = [s for s in _steps(name, job) if str(s.get("name", "")).startswith(start)]
    assert len(found) == 1, (name, start)
    return found[0]


def test_the_pypi_build_is_stamped_and_the_wheel_checked() -> None:
    build = _step("publish-pypi.yml", "build", "Build sdist and wheel")
    assert build["env"]["NOVA_BUILD_SHA"] == "${{ github.sha }}"
    assert build["env"]["NOVA_REQUIRE_BUILD_SHA"] == "1"
    names = [s["name"] for s in _steps("publish-pypi.yml", "build")]
    gate = _step("publish-pypi.yml", "build", "Check the wheel carries this commit")
    assert "check_build_stamp.py wheel" in gate["run"] and '--sha "$GIT_SHA"' in gate["run"]
    assert gate["env"]["GIT_SHA"] == "${{ github.sha }}"
    # The gate runs before anything is attested, uploaded or published.
    assert names.index(gate["name"]) == names.index(build["name"]) + 1


def test_the_release_image_is_built_with_the_commit_and_checked_before_the_scan() -> None:
    build = _step("release-image.yml", "image", "Build candidate")
    assert "NOVA_BUILD_SHA=${{ github.sha }}" in build["with"]["build-args"]
    names = [s["name"] for s in _steps("release-image.yml", "image")]
    gate = _step("release-image.yml", "image", "Check the candidate reports its build commit")
    assert names.index(build["name"]) < names.index(gate["name"])
    scan = next(n for n in names if n.startswith("Scan the candidate digest"))
    assert names.index(gate["name"]) < names.index(scan)
    run = gate["run"]
    assert "linux/amd64" in run and "linux/arm64" in run, "every shipped platform"
    assert "--entrypoint nova" in run and "--version" in run
    assert "check_build_stamp.py version-output" in run and '--sha "$GIT_SHA"' in run
    assert gate["env"]["GIT_SHA"] == "${{ github.sha }}"
    # The gate sits before the first production login.
    assert names.index(gate["name"]) < names.index("Log in to GHCR")


def _run_the_image_gate(
    tmp_path: Path, ref: str, reported: str
) -> subprocess.CompletedProcess[str]:
    """The image gate's own script, with ``docker`` answering *reported* for ``nova --version``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "docker": f"echo 'novafabric {reported} (build {SHA})'",
        "python3": f'exec "{sys.executable}" "$@"',
    }.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    gate = _step("release-image.yml", "image", "Check the candidate reports its build commit")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "GITHUB_REF": ref,
        "GITHUB_REF_NAME": ref.rsplit("/", 1)[-1],
        "GIT_SHA": SHA,
        "DIGEST": "sha256:" + "a" * 64,
        "CANDIDATE_REPO": "localhost:5000/novafabric",
    }
    return subprocess.run(  # noqa: S603
        ["bash", "-c", gate["run"]],  # noqa: S607
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


_PROJECT_VERSION = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"][
    "version"
]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("ref", "reported", "ok"),
    [
        ("refs/tags/v9.8.7", "9.8.7", True),
        ("refs/tags/v9.8.7", _PROJECT_VERSION, False),
        ("refs/heads/main", _PROJECT_VERSION, True),  # scan-only run: the source's version
        ("refs/heads/main", "9.8.7", False),
    ],
)
def test_the_image_gate_requires_the_released_version(
    tmp_path: Path, ref: str, reported: str, ok: bool
) -> None:
    done = _run_the_image_gate(tmp_path, ref, reported)
    assert (done.returncode == 0) is ok, done.stdout + done.stderr


RELEASE_WORKFLOWS = [
    "collector-ci.yml",
    "helm-kind.yml",
    "publish-chart.yml",
    "publish-pypi.yml",
    "release-image.yml",
    "release-verdict-dry-run.yml",
    "require-green-ci.yml",
    "verify-release.yml",
]


@pytest.mark.parametrize("name", RELEASE_WORKFLOWS)
def test_no_release_script_has_a_github_value_pasted_into_it(name: str) -> None:
    """``${{ github.* }}`` reaches a script through ``env:``, so it is data, never script."""
    pasted = [
        (job, step.get("name"))
        for job, spec in _workflow(name)["jobs"].items()
        for step in spec.get("steps", [])
        if re.search(r"\$\{\{\s*github\.", str(step.get("run", "")))
    ]
    assert pasted == []


def test_the_chart_is_stamped_then_checked_after_packaging() -> None:
    run = _step("publish-chart.yml", "chart", "Package chart")["run"]
    stamp = run.index("check_build_stamp.py stamp-chart")
    package = run.index("helm package")
    gate = run.index("check_build_stamp.py chart ")
    assert stamp < package < gate
    assert "$GITHUB_SHA" in run
    kind = _step("helm-kind.yml", "helm-smoke", "Package the chart as the release does")["run"]
    assert kind.index("stamp-chart") < kind.index("helm package")


def test_the_published_artifacts_are_re_checked_for_the_tagged_commit() -> None:
    wf = _workflow("verify-release.yml")
    smoke = {s["name"]: s for s in wf["jobs"]["smoke"]["steps"]}
    for name in ("Install the checked wheel into a fresh venv", "Run the checked image"):
        step = smoke[name]
        assert step["env"]["GIT_SHA"] == "${{ needs.check.outputs.git-sha }}"
        assert '"novafabric $VERSION (build $GIT_SHA)"' in step["run"], name
    chart = next(s for s in wf["jobs"]["check"]["steps"] if str(s.get("name", "")).startswith("Chart - pull"))
    assert chart["env"]["GIT_SHA"] == "${{ steps.source.outputs.git_sha }}"
    assert "novafabric.ai/build-sha" in chart["run"] and "$GIT_SHA" in chart["run"]
    # The source/published comparison must not trip on the one line that differs by design.
    assert chart["run"].count("novafabric.ai/build-sha:") >= 3


def test_the_dockerfile_takes_the_commit_and_copies_the_hook() -> None:
    text = (REPO / "deploy/docker/Dockerfile").read_text(encoding="utf-8")
    builder = text.split("AS builder", 1)[1].split("# ── stage 2", 1)[0]
    assert re.search(r'^ARG NOVA_BUILD_SHA=""$', builder, re.MULTILINE)
    assert "COPY scripts/build_stamp_hook.py scripts/build_stamp_hook.py" in builder
    assert builder.index("ARG NOVA_BUILD_SHA") < builder.index("RUN uv build --wheel")
    # The build context has no .git: without the argument the image is unstamped, not wrong.
    assert ".git" in (REPO / ".dockerignore").read_text(encoding="utf-8").split()
