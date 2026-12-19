"""``publish-chart.yml`` never overwrites a published chart version.

An OCI tag can be overwritten, and ``helm package`` is not reproducible (it records file
times), so a re-run of the chart workflow used to replace a published chart with a new
digest under the same version. The guard step pulls the version before the push. These
tests hold its place in the job and run its script against a stubbed ``helm``:

* not found → push;
* found with the same files → do not push again, succeed (a re-run is safe);
* found with other files → refuse;
* any other error, or a "not found" for some other reference → refuse (fail closed).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "publish-chart.yml"
VERSION = "1.2.3"
REF = "ghcr.io/mskazemi/charts/novafabric"

needs_shell = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("tar") is None, reason="needs bash and tar"
)


def _steps() -> list[dict[str, Any]]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["chart"]["steps"]
    assert isinstance(steps, list)
    return steps


def _index(name_start: str) -> int:
    found = [i for i, s in enumerate(_steps()) if str(s.get("name", "")).startswith(name_start)]
    assert len(found) == 1, name_start
    return found[0]


def test_the_guard_runs_after_login_and_gates_the_push() -> None:
    steps = _steps()
    guard, push = _index("Refuse to overwrite"), _index("Push chart")
    assert _index("Log in to GHCR") < guard < push
    assert steps[guard]["id"] == "existing"
    assert steps[push]["if"] == (
        "steps.existing.outputs.push == 'true' && startsWith(github.ref, 'refs/tags/v')"
    ), "nothing is pushed from a run that is not for a release tag"
    pushes = [s for s in steps if "helm push" in str(s.get("run", ""))]
    assert pushes == [steps[push]], "every helm push must sit behind the guard"


def _tgz(path: Path, files: dict[str, str]) -> None:
    src = path.parent / (path.name + ".src")
    for name, text in files.items():
        target = src / "novafabric" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    with tarfile.open(path, "w:gz") as tar:
        tar.add(src / "novafabric", arcname="novafabric")


CHART = {"Chart.yaml": f"name: novafabric\nversion: {VERSION}\n", "values.yaml": "a: 1\n"}


def _run_guard(
    tmp_path: Path, mode: str, published: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], str]:
    built = tmp_path / "built" / f"novafabric-{VERSION}.tgz"
    built.parent.mkdir()
    _tgz(built, CHART)
    remote = tmp_path / "remote" / f"novafabric-{VERSION}.tgz"
    remote.parent.mkdir()
    _tgz(remote, published or CHART)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    helm = bin_dir / "helm"
    helm.write_text(
        "#!/bin/bash\n"
        '[ "$1" = pull ] || exit 99\n'
        'dest=""; while [ $# -gt 0 ]; do [ "$1" = -d ] && dest="$2"; shift; done\n'
        'case "$STUB_MODE" in\n'
        '  found) cp "$STUB_REMOTE" "$dest/" ;;\n'
        f'  notfound) echo "Error: {REF}:{VERSION}: not found" >&2; exit 1 ;;\n'
        f'  notfound-fetchref) echo "Error: failed to perform \\"FetchReference\\" on source: '
        f'{REF}:{VERSION}: not found" >&2; exit 1 ;;\n'
        f'  notfound-fetchref-other) echo "Error: failed to perform \\"FetchReference\\" on source: '
        f'{REF}:9.9.9: not found" >&2; exit 1 ;;\n'
        f'  notfound-other) echo "Error: {REF}:9.9.9: not found" >&2; exit 1 ;;\n'
        '  denied) echo "Error: failed to authorize: 403 Forbidden" >&2; exit 1 ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    helm.chmod(helm.stat().st_mode | stat.S_IXUSR)

    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    runner_temp = tmp_path / "rt"
    runner_temp.mkdir()
    proc = subprocess.run(
        ["bash", "-e", "-c", str(_steps()[_index("Refuse to overwrite")]["run"])],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_REF_NAME": f"v{VERSION}",
            "GITHUB_OUTPUT": str(out),
            "RUNNER_TEMP": str(runner_temp),
            "OWNER": "MSKazemi",
            "CHART_PATH": str(built),
            "STUB_MODE": mode,
            "STUB_REMOTE": str(remote),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc, out.read_text(encoding="utf-8")


@needs_shell
def test_a_new_version_is_pushed(tmp_path: Path) -> None:
    proc, out = _run_guard(tmp_path, "notfound")
    assert proc.returncode == 0, proc.stderr
    assert out == "push=true\n"


@needs_shell
def test_a_new_version_is_pushed_with_the_helm_3_18_not_found_message(tmp_path: Path) -> None:
    """The pinned Helm reports a missing OCI tag as a failed FetchReference (v0.111.0 chart run)."""
    proc, out = _run_guard(tmp_path, "notfound-fetchref")
    assert proc.returncode == 0, proc.stderr
    assert out == "push=true\n"


@needs_shell
def test_a_fetchref_not_found_for_another_version_is_refused(tmp_path: Path) -> None:
    proc, out = _run_guard(tmp_path, "notfound-fetchref-other")
    assert proc.returncode != 0
    assert "push=true" not in out


@needs_shell
def test_a_rerun_with_the_same_files_succeeds_without_pushing(tmp_path: Path) -> None:
    proc, out = _run_guard(tmp_path, "found")
    assert proc.returncode == 0, proc.stderr
    assert out == "push=false\n"
    assert "already published with the same files" in proc.stdout


@needs_shell
@pytest.mark.parametrize(
    "published",
    [
        {**CHART, "values.yaml": "a: 2\n"},
        {**CHART, "extra.yaml": "x\n"},
        {"Chart.yaml": CHART["Chart.yaml"]},
    ],
    ids=["changed-file", "extra-file", "missing-file"],
)
def test_a_published_version_with_other_files_is_refused(
    tmp_path: Path, published: dict[str, str]
) -> None:
    proc, out = _run_guard(tmp_path, "found", published)
    assert proc.returncode == 1
    assert "refusing to overwrite" in proc.stdout
    assert out == ""


@needs_shell
@pytest.mark.parametrize("mode", ["denied", "notfound-other"])
def test_an_unclear_registry_answer_is_refused(tmp_path: Path, mode: str) -> None:
    proc, out = _run_guard(tmp_path, mode)
    assert proc.returncode == 1
    assert "cannot tell whether" in proc.stdout
    assert out == ""
