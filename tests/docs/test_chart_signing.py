# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""The Helm chart is signed and attested by ``publish-chart.yml`` and checked by ``verify-release.yml``.

Experimental (issue #221): a tag run signs the chart and the daily release check verifies it.
These tests hold the shape that can be held without either (permissions, step order, the signed subject, the identity the
check pins, the cut-over rule) and run the decision scripts against stubbed ``helm``, ``cosign``
and ``gh``. They do not prove that cosign or GitHub accept an OCI Helm chart.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
PUBLISH = REPO / ".github" / "workflows" / "publish-chart.yml"
IMAGE_WORKFLOW = REPO / ".github" / "workflows" / "release-image.yml"
VERIFY = REPO / ".github" / "workflows" / "verify-release.yml"
DOCS = REPO / "docs"
VERSION = "0.116.0"
DIGEST = "sha256:" + "ab" * 32
REF = "ghcr.io/mskazemi/charts/novafabric"

needs_shell = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("tar") is None, reason="needs bash and tar"
)


def _load(path: Path) -> dict[Any, Any]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def _publish_steps() -> list[dict[str, Any]]:
    steps = _load(PUBLISH)["jobs"]["chart"]["steps"]
    assert isinstance(steps, list)
    return steps


def _pub(name_start: str) -> dict[str, Any]:
    found = [s for s in _publish_steps() if str(s.get("name", "")).startswith(name_start)]
    assert len(found) == 1, name_start
    return found[0]


def _pub_index(name_start: str) -> int:
    return _publish_steps().index(_pub(name_start))


def _verify_step(name_start: str) -> dict[str, Any]:
    steps = _load(VERIFY)["jobs"]["check"]["steps"]
    found = [s for s in steps if str(s.get("name", "")).startswith(name_start)]
    assert len(found) == 1, name_start
    return found[0]


# --------------------------------------------------------------------------- publish-chart.yml


def test_only_the_chart_job_can_mint_an_identity_token_or_write_attestations() -> None:
    doc = _load(PUBLISH)
    assert doc["permissions"] == {"contents": "read"}
    for name, job in doc["jobs"].items():
        perms = job.get("permissions") or {}
        if name == "chart":
            assert perms.get("id-token") == "write"
            assert perms.get("attestations") == "write"
            assert perms.get("packages") == "write"
        else:
            assert "id-token" not in perms and "attestations" not in perms, name


def test_signing_follows_the_push_and_runs_only_for_a_release_tag() -> None:
    push = _pub_index("Push chart")
    order = [
        _pub_index("Resolve the published chart digest"),
        _pub_index("Install cosign"),
        _pub_index("Sign the chart"),
        _pub_index("Attest build provenance of the chart"),
    ]
    assert push < order[0] < order[1] < order[2] < order[3]
    for index in order:
        assert _publish_steps()[index]["if"] == "startsWith(github.ref, 'refs/tags/v')"


def test_the_signing_steps_do_not_depend_on_the_push_having_happened() -> None:
    """A re-run finds the chart published with the same files and must still sign it."""
    for name in (
        "Resolve the published chart digest",
        "Install cosign",
        "Sign the chart",
        "Attest build provenance",
    ):
        assert "steps.existing" not in str(_pub(name).get("if", "")), name


def test_the_signed_subject_is_the_digest_of_what_the_registry_serves() -> None:
    resolve = _pub("Resolve the published chart digest")
    assert resolve["id"] == "published"
    run = str(resolve["run"])
    assert "helm pull" in run and "diff -r" in run  # content equals the package just built
    assert "scripts/release_chart_check.py digest" in run
    sign = _pub("Sign the chart")
    assert sign["env"]["DIGEST"] == "${{ steps.published.outputs.digest }}"
    assert sign["env"]["REF"] == "${{ steps.published.outputs.ref }}"
    assert 'cosign sign "$REF@$DIGEST"' in str(sign["run"])  # the digest, never a tag
    attest = _pub("Attest build provenance of the chart")
    assert attest["with"]["subject-name"] == "${{ steps.published.outputs.ref }}"
    assert attest["with"]["subject-digest"] == "${{ steps.published.outputs.digest }}"
    assert attest["with"]["push-to-registry"] is True


def test_cosign_and_the_attest_action_are_the_ones_the_image_workflow_uses() -> None:
    def pins(path: Path) -> dict[str, str]:
        text = path.read_text(encoding="utf-8")
        return {
            "installer": re.findall(r"uses: (sigstore/cosign-installer@\S+)", text)[0],
            "cosign": re.findall(r"cosign-release: '([^']+)'", text)[0],
            "attest": re.findall(r"uses: (actions/attest-build-provenance@\S+)", text)[0],
        }

    assert pins(PUBLISH) == pins(IMAGE_WORKFLOW)


def test_no_script_interpolates_an_expression_and_the_token_comes_through_env() -> None:
    # The steps added for signing; the older packaging steps are held by their own tests.
    for name in ("Resolve the published chart digest", "Install cosign", "Sign the chart"):
        assert "${{" not in str(_pub(name).get("run", "")), name
    sign = _pub("Sign the chart")
    assert sign["env"]["REGISTRY_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert "--password-stdin" in str(sign["run"])


def _tgz(path: Path, files: dict[str, str]) -> None:
    src = path.parent / (path.name + ".src")
    for name, text in files.items():
        target = src / "novafabric" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    with tarfile.open(path, "w:gz") as tar:
        tar.add(src / "novafabric", arcname="novafabric")


CHART = {"Chart.yaml": f"name: novafabric\nversion: {VERSION}\n", "values.yaml": "a: 1\n"}


def _run_resolve(
    tmp_path: Path, mode: str, published: dict[str, str] | None = None, pull_log: str | None = None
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
    log = pull_log if pull_log is not None else f"Pulled: {REF}:{VERSION}\\nDigest: {DIGEST}\\n"
    helm.write_text(
        "#!/bin/bash\n"
        '[ "$1" = pull ] || exit 99\n'
        'dest=""; while [ $# -gt 0 ]; do [ "$1" = -d ] && dest="$2"; shift; done\n'
        'case "$STUB_MODE" in\n'
        f'  found) cp "$STUB_REMOTE" "$dest/"; printf "{log}" ;;\n'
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
        ["bash", "-e", "-c", str(_pub("Resolve the published chart digest")["run"])],
        cwd=REPO,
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
def test_the_digest_of_the_published_chart_is_resolved(tmp_path: Path) -> None:
    proc, out = _run_resolve(tmp_path, "found")
    assert proc.returncode == 0, proc.stderr
    assert out == f"ref={REF}\ndigest={DIGEST}\n"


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
def test_a_registry_chart_that_is_not_the_package_just_built_is_never_signed(
    tmp_path: Path, published: dict[str, str]
) -> None:
    proc, out = _run_resolve(tmp_path, "found", published=published)
    assert proc.returncode != 0
    assert "digest=" not in out


@needs_shell
def test_a_chart_that_cannot_be_pulled_is_never_signed(tmp_path: Path) -> None:
    proc, out = _run_resolve(tmp_path, "denied")
    assert proc.returncode != 0
    assert out == ""


@needs_shell
@pytest.mark.parametrize(
    "log",
    ["Pulled: x\\n", f"Digest: {DIGEST}\\nDigest: sha256:{'cd' * 32}\\n", "Digest: latest\\n"],
    ids=["no-digest", "two-digests", "malformed-digest"],
)
def test_a_pull_without_exactly_one_digest_is_never_signed(tmp_path: Path, log: str) -> None:
    proc, out = _run_resolve(tmp_path, "found", pull_log=log)
    assert proc.returncode != 0
    assert "digest=" not in out


# --------------------------------------------------------------------------- verify-release.yml


def _signature_block() -> str:
    run = str(_verify_step("Chart - pull")["run"])
    match = re.search(r"^( *)signed=\$\(.*?^\1esac\n", run, re.DOTALL | re.MULTILINE)
    assert match, "the chart signature check moved; update this test"
    return match.group(0)


def test_the_chart_check_pins_the_publish_chart_identity_and_the_tag_commit() -> None:
    step = _verify_step("Chart - pull")
    block = _signature_block()
    assert step["env"]["GIT_SHA"] == "${{ steps.source.outputs.git_sha }}"
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert (
        '--certificate-identity "https://github.com/$GITHUB_REPOSITORY/.github/workflows/'
        'publish-chart.yml@refs/tags/$TAG"'
    ) in block
    assert '--certificate-oidc-issuer "$OIDC_ISSUER"' in block
    assert '--certificate-github-workflow-sha "$GIT_SHA"' in block
    assert 'gh attestation verify "oci://$ref"' in block
    assert '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/publish-chart.yml"' in block
    assert '--source-ref "refs/tags/$TAG"' in block
    assert '--source-digest "$GIT_SHA"' in block
    assert "certificate-identity-regexp" not in block
    assert "|| true" not in block


def test_the_chart_signature_is_checked_before_the_manifest_is_written() -> None:
    names = [s.get("name", "") for s in _load(VERIFY)["jobs"]["check"]["steps"]]
    chart = next(i for i, n in enumerate(names) if n.startswith("Chart - pull"))
    manifest = names.index("Write and check the release manifest")
    assert chart < manifest
    assert chart > names.index("Install cosign")


def test_the_docs_give_the_identity_the_check_pins() -> None:
    text = (DOCS / "release-manifest.md").read_text(encoding="utf-8")
    identity = (
        "https://github.com/MSKazemi/novafabric/.github/workflows/publish-chart.yml@refs/tags/"
    )
    assert identity in text
    assert "experimental" in text.lower()


def _run_signature_block(
    tmp_path: Path, version: str, cosign_rc: int = 0, gh_rc: int = 0
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    calls = tmp_path / "calls.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    for name, rc in (("cosign", cosign_rc), ("gh", gh_rc)):
        tool = bin_dir / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\nexit {rc}\n', encoding="utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    script = _signature_block() + 'echo "reached-end"\n'
    proc = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=REPO,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "VERSION": version,
            "TAG": f"v{version}",
            "GIT_SHA": "a" * 40,
            "CHART": f"oci://{REF}",
            "digest": DIGEST,
            "GITHUB_REPOSITORY": "MSKazemi/novafabric",
            "OIDC_ISSUER": "https://token.actions.githubusercontent.com",
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc, calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []


@needs_shell
@pytest.mark.parametrize("version", ["0.115.0", "0.115.1", "0.114.0", "0.9.0"])
def test_a_release_published_before_chart_signing_is_not_asked_for_a_signature(
    tmp_path: Path, version: str
) -> None:
    proc, calls = _run_signature_block(tmp_path, version)
    assert proc.returncode == 0, proc.stderr
    assert calls == []
    assert "reached-end" in proc.stdout and "published before the chart was signed" in proc.stdout


@needs_shell
@pytest.mark.parametrize("version", ["0.116.0", "0.116.1", "0.200.0"])
def test_a_release_from_the_cut_over_on_is_verified_against_its_digest(
    tmp_path: Path, version: str
) -> None:
    proc, calls = _run_signature_block(tmp_path, version)
    assert proc.returncode == 0, proc.stderr
    ref = f"{REF}@{DIGEST}"
    assert len(calls) == 2
    assert calls[0].startswith(f"cosign verify {ref} ")
    assert f"publish-chart.yml@refs/tags/v{version}" in calls[0]
    assert f"--certificate-github-workflow-sha {'a' * 40}" in calls[0]
    assert calls[1].startswith(f"gh attestation verify oci://{ref} ")
    assert f"--source-ref refs/tags/v{version}" in calls[1]
    assert f"--source-digest {'a' * 40}" in calls[1]


@needs_shell
def test_a_failed_signature_check_fails_the_step_and_a_failed_attestation_check_too(
    tmp_path: Path,
) -> None:
    proc, calls = _run_signature_block(tmp_path / "a", "0.116.0", cosign_rc=1)
    assert proc.returncode != 0 and "reached-end" not in proc.stdout
    assert len(calls) == 1  # the attestation is not even tried
    proc, calls = _run_signature_block(tmp_path / "b", "0.116.0", gh_rc=1)
    assert proc.returncode != 0 and "reached-end" not in proc.stdout
    assert len(calls) == 2


@needs_shell
def test_a_version_the_cut_over_cannot_read_fails_closed(tmp_path: Path) -> None:
    proc, calls = _run_signature_block(tmp_path, "latest")
    assert proc.returncode != 0 and "reached-end" not in proc.stdout
    assert calls == []
