"""The Kind chart smoke workflow keeps the shape issue #224 asks for.

``.github/workflows/helm-kind.yml`` is the only job that installs the Helm chart into a
cluster; ``release-toolchain.yml`` only lints, renders and packages it. A job like this
decays quietly: a path filter that stops matching the chart, a step that stops running the
upgrade, or a diagnostics dump that starts printing a Secret all still produce a green
check. These assertions read the workflow and ``scripts/helm_kind_smoke.sh`` as text and
YAML; they never start a cluster.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "helm-kind.yml"
SCRIPT = REPO / "scripts" / "helm_kind_smoke.sh"

_PINNED_USES = re.compile(
    r"^\s*(?:-\s*)?uses:\s*[\w.-]+/[\w./-]+@[0-9a-f]{40}\s+#\s*v\d[\w.-]*\s*$"
)


def _doc() -> dict[Any, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers() -> dict[str, Any]:
    doc = _doc()
    # PyYAML (YAML 1.1) reads the bare key `on` as the boolean True.
    return doc.get("on", doc.get(True)) or {}


def _job() -> dict[str, Any]:
    jobs = _doc()["jobs"]
    assert list(jobs) == ["helm-smoke"], f"expected one job `helm-smoke`, found {list(jobs)}"
    return jobs["helm-smoke"]


def _steps() -> list[dict[str, Any]]:
    return [s for s in _job()["steps"] if isinstance(s, dict)]


def _script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_files_exist() -> None:
    assert WORKFLOW.is_file()
    assert SCRIPT.is_file()


@pytest.mark.parametrize(
    "path",
    [
        "deploy/helm/**",
        "src/novafabric/server/**",
        "deploy/docker/Dockerfile",
        "alembic/**",
        "src/novafabric/migrations/**",
        "src/novafabric/metadata_store/**",
        "pyproject.toml",
        "uv.lock",
        ".github/workflows/helm-kind.yml",
        "scripts/helm_kind_smoke.sh",
    ],
)
def test_runs_on_pull_requests_touching_the_chart_server_image_or_itself(path: str) -> None:
    assert path in _triggers()["pull_request"]["paths"]


def test_also_runs_nightly_and_on_demand() -> None:
    triggers = _triggers()
    assert triggers.get("schedule"), "no nightly schedule"
    assert "workflow_dispatch" in triggers


def test_least_privilege_and_bounded() -> None:
    assert _doc()["permissions"] == {"contents": "read"}
    job = _job()
    assert "permissions" not in job, "the job must not widen the workflow's permissions"
    assert job["runs-on"] == "ubuntu-24.04"
    assert 0 < int(job["timeout-minutes"]) <= 60
    assert job["if"] == "github.repository == 'MSKazemi/novafabric'"


def test_every_action_is_pinned_to_a_commit_sha_with_a_version_comment() -> None:
    lines = [ln for ln in WORKFLOW.read_text(encoding="utf-8").splitlines() if "uses:" in ln]
    assert lines, "no actions found"
    unpinned = [ln.strip() for ln in lines if not _PINNED_USES.match(ln)]
    assert not unpinned, f"actions not pinned to a 40-hex SHA with a `# vX` comment: {unpinned}"


def test_image_is_built_from_the_tree_and_never_pushed() -> None:
    builds = [s for s in _steps() if str(s.get("uses", "")).startswith("docker/build-push-action@")]
    assert len(builds) == 1
    with_ = builds[0]["with"]
    assert with_["file"] == "deploy/docker/Dockerfile"
    assert with_["context"] == "."
    assert with_["push"] is False
    assert with_["load"] is True


def test_helm_binary_is_checksum_verified() -> None:
    env = _job()["env"]
    assert re.fullmatch(r"[0-9a-f]{64}", env["HELM_SHA256"])
    install = next(s for s in _steps() if "get.helm.sh" in str(s.get("run", "")))
    assert "sha256sum -c" in install["run"]


def test_image_is_loaded_into_kind_and_never_pulled() -> None:
    runs = "\n".join(str(s.get("run", "")) for s in _steps())
    assert "kind load docker-image" in runs
    assert "pullPolicy: Never" in _script()


def test_the_lifecycle_runs_through_the_script() -> None:
    runs = [str(s.get("run", "")) for s in _steps()]
    assert any("scripts/helm_kind_smoke.sh run" in r for r in runs)


def test_failure_diagnostics_are_collected_and_uploaded() -> None:
    steps = _steps()
    collect = [s for s in steps if "helm_kind_smoke.sh diagnostics" in str(s.get("run", ""))]
    upload = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(collect) == 1 and len(upload) == 1
    for step in (collect[0], upload[0]):
        assert step.get("if") in ("failure()", "always()"), step
    assert steps.index(collect[0]) < steps.index(upload[0])
    # The state directory holds the generated secrets; only the diagnostics dir is uploaded.
    assert "helm-kind-diagnostics" in upload[0]["with"]["path"]
    assert "helm-kind-smoke" not in upload[0]["with"]["path"]
    assert int(upload[0]["with"]["retention-days"]) <= 14


def test_script_is_strict_bash() -> None:
    text = _script()
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "\nset -euo pipefail\n" in text
    assert not re.search(r"^\s*set\s+-[a-z]*x", text, re.MULTILINE), "set -x would trace secrets"


def test_script_exercises_install_smoke_upgrade_and_rollback() -> None:
    text = _script()
    for needle in ("helm install", "helm upgrade", "helm rollback", "port-forward"):
        assert needle in text, needle
    # Authenticated call, the same call without a token, and with a wrong one.
    assert re.search(r'expect_status "\$phase" "authenticated API call" "200" /v0/version', text)
    assert re.search(r'expect_status "\$phase" "no token" "401\|403" /v0/version\n', text)
    assert re.search(r'expect_status "\$phase" "wrong token" "401\|403" /v0/version', text)
    assert '"200" /livez' in text and '"200" /readyz' in text
    # Smoked after each of the three lifecycle steps.
    for phase in ("install", "upgrade", "rollback"):
        assert re.search(rf"^\s*smoke {phase}$", text, re.MULTILINE), phase


def test_script_uses_real_chart_keys_and_the_existing_secret() -> None:
    text = _script()
    values = (REPO / "deploy" / "helm" / "novafabric" / "values.yaml").read_text(encoding="utf-8")
    chart = yaml.safe_load(values)
    assert "existingSecret" in chart["externalDatabase"]
    assert "upgradeAcknowledged" in chart
    assert "extraEnv" in chart
    assert "existingSecret: ${DB_SECRET}" in text
    assert "postgres:\n  enabled: false" in text
    # The server pins its local bearer token from this variable.
    token_module = (REPO / "src" / "novafabric" / "server" / "local_token.py").read_text()
    assert 'TOKEN_ENV: Final[str] = "NOVAFABRIC_SERVER_TOKEN"' in token_module
    assert "name: NOVAFABRIC_SERVER_TOKEN" in text


def test_script_never_puts_a_secret_value_on_a_command_line_or_in_output() -> None:
    text = _script()
    # Secrets are created from files, not literals (a literal sits in the process argv).
    assert "--from-literal" not in text
    assert text.count("--from-file=") >= 2
    # curl reads the Authorization header from a file.
    assert '-H "@$header_file"' in text
    assert "Bearer $" not in text.replace("Bearer %s", "")
    # Secret objects are listed by name only, never dumped.
    for line in text.splitlines():
        if re.search(r"\bget\s+secrets?\b", line):
            assert not re.search(r"-o\s*(yaml|json|jsonpath|go-template)", line), line
    assert "describe secret" not in text
    # Every collected file is checked for the generated values.
    assert "grep -rlF -f" in text
    assert "assert_no_secret_in" in text


def test_ci_exercises_the_stock_single_database_path() -> None:
    """No CI-only migration or DSN override: the chart's own init container is tested.

    The first run of this job found the chart migrating the MetadataStore track into
    the database the server's schema-skew guard reads as the registry track. A CI
    workaround would hide a regression of the chart fix, so none may come back.
    """
    text = _script()
    assert "--track" not in text
    assert "NOVAFABRIC_POSTGRES_DSN" not in text
    assert "NOVAFABRIC_METADATA_DSN" not in text
    assert "CREATE DATABASE" not in text


def test_smoke_covers_the_metadata_store_bootstrap() -> None:
    text = _script()
    assert re.search(
        r'expect_status "\$phase" "metrics[^"]*" "200" /metrics "\$STATE_DIR/auth-header"', text
    )
    assert 'check_database "$phase"' in text
    # Registry-track stamp, and the tenant tables with forced RLS (bootstrap's last step).
    assert "^p[0-9]+$" in text
    for table in ("runs", "capsules", "signatures", "retention_policies"):
        assert f"'{table}'" in text
    assert "relforcerowsecurity" in text
    postgres = (REPO / "src" / "novafabric" / "metadata_store" / "postgres.py").read_text()
    assert '_TENANT_TABLES = ("runs", "capsules", "signatures", "retention_policies")' in postgres


def test_every_workflow_installs_the_helm_the_kind_gate_proves() -> None:
    # The gate installs the chart with one Helm; the push and the checks must use the same.
    gate = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (job,) = gate["jobs"].values()
    expected = job["env"]["HELM_VERSION"]
    pins: dict[str, str] = {}
    for path in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, spec in (doc.get("jobs") or {}).items():
            for step in spec.get("steps") or []:
                if str(step.get("uses", "")).startswith("azure/setup-helm@"):
                    pins[f"{path.name}:{name}"] = str((step.get("with") or {}).get("version"))
    # Every job that runs helm outside the gate, so none falls back to the runner's own Helm.
    assert {
        "airgap-bundle.yml:core-bundle",
        "publish-chart.yml:chart",
        "release-toolchain.yml:chart-toolchain",
        "verify-release.yml:check",
    } <= set(pins)
    assert {k: v for k, v in pins.items() if v != expected} == {}


def test_the_kind_node_image_is_pinned_and_matches_the_schema_check() -> None:
    kind = next(s for s in _steps() if str(s.get("uses", "")).startswith("helm/kind-action@"))
    assert re.fullmatch(r"v\d+\.\d+\.\d+", kind["with"]["version"])
    image = kind["with"]["node_image"]
    m = re.fullmatch(r"kindest/node:v(\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}", image)
    assert m, image
    # kubeconform validates the chart against the Kubernetes version the cluster runs.
    check = (REPO / "scripts" / "chart_schema_check.sh").read_text(encoding="utf-8")
    assert f'KUBERNETES_VERSION="${{KUBERNETES_VERSION:-{m.group(1)}}}"' in check


def test_the_live_runner_smoke_pins_the_same_kind_as_the_workflow() -> None:
    """scripts/kind_live_runner_smoke.sh refuses another Kind release by default, so its pins follow CI's."""
    kind = next(s for s in _steps() if str(s.get("uses", "")).startswith("helm/kind-action@"))
    smoke = (REPO / "scripts" / "kind_live_runner_smoke.sh").read_text(encoding="utf-8")
    assert f'KIND_VERSION="{kind["with"]["version"]}"' in smoke
    assert f'KIND_NODE_IMAGE="{kind["with"]["node_image"]}"' in smoke


def test_kind_cleanup_never_fails_the_job() -> None:
    kind = next(s for s in _steps() if str(s.get("uses", "")).startswith("helm/kind-action@"))
    assert kind["with"]["ignore_failed_clean"] is True


# --- Upgrade from the newest PUBLISHED release (#224) ---------------------------------


def _step(name: str) -> dict[str, Any]:
    matches = [s for s in _steps() if s.get("name") == name]
    assert len(matches) == 1, f"expected one step named {name!r}"
    return matches[0]


def _resolve_published(
    tmp_path: Path,
    tags: list[str],
    *,
    tree: str = "0.111.0",
    gh_exit: int = 0,
    release_tag: str = "",
    missing_charts: str = "",
    missing_images: str = "",
    registry_error: str = "",
) -> tuple[int, str, str]:
    """Run the release-resolving step against a `gh` stub that lists ``tags``.

    The stub fails unless it is asked to exclude drafts and pre-releases, so dropping
    either flag fails these tests, not only the text check below.
    """
    import os
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    listing = " ".join(f"'{t}'" for t in tags)
    gh.write_text(
        "#!/bin/sh\n"
        'case " $* " in *" --exclude-drafts "*) ;; *) echo "no --exclude-drafts" >&2; exit 3;; esac\n'
        'case " $* " in *" --exclude-pre-releases "*) ;; *) echo "no --exclude-pre-releases" >&2;'
        " exit 3;; esac\n"
        f"[ {gh_exit} -eq 0 ] || {{ echo 'HTTP 502' >&2; exit {gh_exit}; }}\n"
        f"printf '%s\\n' {listing}\n"
    )
    gh.chmod(0o755)
    # helm and docker stubs answer as GHCR does: the exact "not found" text for a
    # version listed as missing, another error for $STUB_REGISTRY_ERROR, else 0.
    helm = bin_dir / "helm"
    helm.write_text(
        "#!/bin/sh\n"
        'v=""; while [ $# -gt 0 ]; do [ "$1" = --version ] && v="$2"; shift; done\n'
        'case " $STUB_REGISTRY_ERROR " in *" $v "*) echo "Error: 502 Bad Gateway" >&2; exit 1;; esac\n'
        'case " $STUB_MISSING_CHARTS " in *" $v "*) echo "Error: failed to perform \\"FetchReference\\"'
        ' on source: ghcr.io/mskazemi/charts/novafabric:$v: not found" >&2; exit 1;; esac\n'
        "exit 0\n"
    )
    helm.chmod(0o755)
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        '[ "$1 $2" = "manifest inspect" ] || exit 9\n'
        'v="${3##*:}"\n'
        '[ -n "$v" ] || exit 9\n'
        'case " $STUB_MISSING_IMAGES " in *" $v "*) echo "manifest unknown" >&2; exit 1;; esac\n'
        "exit 0\n"
    )
    docker.chmod(0o755)
    work = tmp_path / "tree"
    work.mkdir()
    (work / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{tree}"\n')
    output = tmp_path / "out"
    output.write_text("")
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_REPOSITORY_OWNER": "MSKazemi",
        "GH_TOKEN": "unused",
        "RELEASE_TAG": release_tag,
        "STUB_MISSING_CHARTS": missing_charts,
        "STUB_MISSING_IMAGES": missing_images,
        "STUB_REGISTRY_ERROR": registry_error,
    }
    script = _step("Find the newest published release")["run"]
    proc = subprocess.run(
        ["bash", "-c", script],
        env=env,
        cwd=work,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return proc.returncode, output.read_text(), proc.stdout + proc.stderr


def test_the_newest_published_release_is_found_numerically(tmp_path: Path) -> None:
    rc, out, _ = _resolve_published(
        tmp_path, ["v0.110.9", "v0.110.10", "v0.111.0-rc.1", "v0.99.0", "nightly"]
    )
    assert rc == 0
    assert out == "version=0.110.10\n"


def test_a_release_newer_than_the_tree_is_never_chosen(tmp_path: Path) -> None:
    # An older ref (a manual run, a backport base) must not "upgrade" downwards.
    rc, out, _ = _resolve_published(tmp_path, ["v0.109.0", "v0.110.0", "v0.111.0"], tree="0.110.0")
    assert rc == 0
    assert out == "version=0.110.0\n"


def test_no_published_release_fails_the_job(tmp_path: Path) -> None:
    rc, out, log = _resolve_published(tmp_path, ["nightly", "v1.0.0-rc.1", "v9.0.0"])
    assert rc != 0
    assert out == ""
    assert "::error::No published" in log


def test_a_gh_failure_is_not_reported_as_no_release(tmp_path: Path) -> None:
    rc, out, log = _resolve_published(tmp_path, ["v0.110.0"], gh_exit=1)
    assert rc != 0
    assert out == ""
    assert "HTTP 502" in log
    assert "No published" not in log


def test_release_listing_excludes_drafts_and_prereleases() -> None:
    run = _step("Find the newest published release")["run"]
    assert "--exclude-drafts" in run and "--exclude-pre-releases" in run
    assert "${{" not in run


def test_the_published_upgrade_runs_in_its_own_namespace_and_state_dir() -> None:
    steps = _steps()
    first = next(s for s in steps if "helm_kind_smoke.sh run" in str(s.get("run", "")))
    step = _step("Upgrade from the published release, roll back")
    assert steps.index(first) < steps.index(step)
    assert 'upgrade-from-published "$PUBLISHED_VERSION"' in step["run"]
    assert "${{" not in step["run"]
    env = step["env"]
    assert env["PUBLISHED_VERSION"] == "${{ steps.published.outputs.version }}"
    assert env["NAMESPACE"] not in ("", "nova-ci")
    # Its own local port, so a forwarder left from the first lifecycle cannot answer.
    assert env["LOCAL_PORT"] != "18433"
    assert 'LOCAL_PORT="${LOCAL_PORT:-18433}"' in _script()
    # Its generated secrets live outside the uploaded diagnostics directory.
    assert "helm-kind-smoke" in env["STATE_DIR"]
    assert "helm-kind-diagnostics" not in env["STATE_DIR"]
    collect = next(s for s in steps if "helm_kind_smoke.sh diagnostics" in str(s.get("run", "")))
    assert f"NAMESPACE={env['NAMESPACE']}" in collect["run"]
    assert "helm-kind-smoke-upgrade" in collect["run"]


def test_the_script_refuses_a_malformed_published_version() -> None:
    import subprocess

    for bad in ("", "0.110", "v0.110.0", "0.110.0; rm -rf /"):
        proc = subprocess.run(
            ["bash", str(SCRIPT), "upgrade-from-published", bad],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            cwd=REPO,
        )
        assert proc.returncode == 1, bad
        assert "usage:" in proc.stderr, bad


def test_the_published_lifecycle_pins_versions_and_checks_each_step() -> None:
    text = _script()
    body = text[text.index("cmd_upgrade_from_published() {") :]
    body = body[: body.index("\n}\n")]
    # The published chart, pulled at the requested version and checked to be that version.
    assert 'helm pull "$PUBLISHED_CHART" --version "$version"' in text
    assert 'grep -qx "version: $version"' in text
    assert 'PUBLISHED_CHART="${PUBLISHED_CHART:-oci://ghcr.io/mskazemi/charts/novafabric}"' in text
    # Installed with the published image; the upgrade switches to this tree's image and
    # the rollback switches back, both checked on the Deployment.
    assert 'tag: "${version}"' in text
    assert '"$(nova_image)" = "${IMAGE_REPO}:${IMAGE_TAG}"' in text
    assert '"$(nova_image)" = "$PUBLISHED_IMAGE"' in text
    order = [
        "install_published",
        "smoke published",
        "write_marker",
        "upgrade_to_tree",
        "smoke upgrade",
        "check_retention upgrade",
        "rollback_to_published",
        "smoke rollback",
        "check_retention rollback",
        "leak_check",
    ]
    positions = [body.index(step) for step in order]
    assert positions == sorted(positions), "lifecycle steps out of order"
    # Rolled back only while the schema is unchanged; otherwise a visible warning.
    assert 'if [ "$before" = "$after" ]; then' in body
    assert "::warning::" in body
    assert "upgrade-guide.md" in body


def test_the_port_forward_is_kubectl_itself_and_is_checked() -> None:
    """A forwarder started through the kc() function outlived its phase (#526's first run).

    `kc port-forward ... &` backgrounds a subshell, so `$!` is the subshell and
    `kill "$PF_PID"` left kubectl forwarding. The next lifecycle's forwarder could not
    bind the port, and its smoke reached the first lifecycle's release.
    """
    text = _script()
    assert "kc port-forward" not in text
    assert 'kubectl --namespace "$NAMESPACE" port-forward "svc/$FULLNAME"' in text
    smoke = text[text.index("smoke() {") :]
    smoke = smoke[: smoke.index("\n}\n")]
    # The port must be free before the forwarder starts, and the forwarder alive after.
    assert smoke.index("already answers before the port-forward started") < smoke.index(
        'port-forward "svc/$FULLNAME"'
    )
    assert smoke.count('kill -0 "$PF_PID"') >= 2


def test_a_failed_stamp_read_fails_instead_of_skipping_the_rollback() -> None:
    text = _script()
    stamps = text[text.index("schema_stamps() {") :]
    stamps = stamps[: stamps.index("\n}\n")]
    assert "^p[0-9]+$" in stamps and "^v[0-9]+$" in stamps
    assert stamps.count("die ") >= 2


# --- Called by publish-chart.yml as the release gate (#224) ----------------------------


def test_the_workflow_is_callable_with_a_release_tag() -> None:
    call = _triggers()["workflow_call"]
    tag = call["inputs"]["release-tag"]
    assert tag["type"] == "string" and tag["required"] is False and tag["default"] == ""
    assert _job()["env"]["RELEASE_TAG"] == "${{ inputs.release-tag }}"
    # The same input on a manual run rehearses the release path before a tag exists.
    dispatch = _triggers()["workflow_dispatch"]["inputs"]["release-tag"]
    assert dispatch["type"] == "string" and dispatch["default"] == ""


def test_a_release_upgrades_from_the_newest_strictly_older_release(tmp_path: Path) -> None:
    # release.yml creates v0.111.0's GitHub release while publish-chart runs, before
    # its chart exists: the gate must not try to pull the chart it is about to push.
    rc, out, _ = _resolve_published(
        tmp_path, ["v0.110.0", "v0.111.0"], tree="0.111.0", release_tag="v0.111.0"
    )
    assert rc == 0
    assert out == "version=0.110.0\n"


def _package(tmp_path: Path, release_tag: str) -> tuple[int, str, str, list[str]]:
    import os
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    helm = bin_dir / "helm"
    calls = tmp_path / "helm-calls"
    helm.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{calls}'\n")
    helm.chmod(0o755)
    github_env = tmp_path / "github-env"
    github_env.write_text("")
    step = _step("Package the chart as the release does")
    assert step["if"] == "env.RELEASE_TAG != ''"
    # The step stamps the commit into Chart.yaml in its working directory: give it a copy,
    # never the checkout under test.
    work = tmp_path / "work"
    (work / "deploy" / "helm" / "novafabric").mkdir(parents=True)
    (work / "scripts").mkdir()
    shutil.copy(REPO / "deploy/helm/novafabric/Chart.yaml", work / "deploy/helm/novafabric/Chart.yaml")
    shutil.copy(REPO / "scripts/check_build_stamp.py", work / "scripts/check_build_stamp.py")
    proc = subprocess.run(
        ["bash", "-c", step["run"]],
        cwd=work,
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "RELEASE_TAG": release_tag,
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_ENV": str(github_env),
            "GITHUB_SHA": "0123456789abcdef0123456789abcdef01234567",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    made = calls.read_text().splitlines() if calls.exists() else []
    return proc.returncode, github_env.read_text(), proc.stdout + proc.stderr, made


def test_a_release_installs_the_chart_packaged_at_the_release_version(tmp_path: Path) -> None:
    rc, env, _, calls = _package(tmp_path, "v0.111.0")
    assert rc == 0
    assert calls == [
        f"package deploy/helm/novafabric --version 0.111.0 --app-version 0.111.0 "
        f"--destination {tmp_path}/release-chart"
    ]
    assert env == f"CHART={tmp_path}/release-chart/novafabric-0.111.0.tgz\n"
    # The chart is packaged with the commit recorded in it, as publish-chart.yml does.
    stamped = (tmp_path / "work/deploy/helm/novafabric/Chart.yaml").read_text()
    assert 'novafabric.ai/build-sha: "0123456789abcdef0123456789abcdef01234567"' in stamped
    # The same flags publish-chart.yml packages the pushed chart with.
    publish = (REPO / ".github" / "workflows" / "publish-chart.yml").read_text()
    assert (
        'helm package deploy/helm/novafabric \\\n            --version "$version" \\\n            --app-version "$version"'
        in publish
    )


@pytest.mark.parametrize("bad", ["main", "0.111.0", "v0.111", "v0.111.0-rc.1", "v1.2.3;x"])
def test_a_non_release_tag_is_refused_before_packaging(tmp_path: Path, bad: str) -> None:
    rc, env, log, calls = _package(tmp_path, bad)
    assert rc != 0
    assert env == "" and calls == []
    assert "::error::" in log


def test_the_script_installs_a_packaged_chart() -> None:
    text = _script()
    assert '[[ -f "$CHART" && "$CHART" == *.tgz ]]' in text


def test_no_release_older_than_the_floor_is_used(tmp_path: Path) -> None:
    # 0.109.0's stock chart crash-loops in server mode on one database; a lifecycle
    # starting there tests that old defect, not the release being published.
    rc, out, log = _resolve_published(tmp_path, ["v0.108.0", "v0.109.0"], tree="0.111.0")
    assert rc != 0
    assert out == ""
    assert "::error::No published" in log


def test_a_release_rehearsal_below_the_floor_skips_with_a_warning(tmp_path: Path) -> None:
    rc, out, log = _resolve_published(
        tmp_path, ["v0.109.0", "v0.110.0"], tree="0.110.0", release_tag="v0.110.0"
    )
    assert rc == 0
    assert out == "version=\n"
    assert "::warning::" in log
    assert _step("Upgrade from the published release, roll back")["if"] == (
        "steps.published.outputs.version != ''"
    )


def test_a_release_whose_chart_was_never_pushed_is_passed_over(tmp_path: Path) -> None:
    # v0.111.0's gate failed: its GitHub release exists, its chart does not. The patch
    # release must start from v0.110.0, not fail on the missing chart forever after.
    rc, out, log = _resolve_published(
        tmp_path,
        ["v0.110.0", "v0.111.0", "v0.111.1"],
        tree="0.111.1",
        release_tag="v0.111.1",
        missing_charts="0.111.0",
    )
    assert rc == 0
    assert out == "version=0.110.0\n"
    assert "::warning::Release v0.111.0 has no published chart" in log


def test_a_release_whose_image_was_never_pushed_is_passed_over(tmp_path: Path) -> None:
    # release-image.yml's scan gate refused v0.111.0: chart pushed, image not.
    rc, out, log = _resolve_published(
        tmp_path, ["v0.110.0", "v0.111.0"], tree="0.111.1", missing_images="0.111.0"
    )
    assert rc == 0
    assert out == "version=0.110.0\n"
    assert "::warning::Release v0.111.0 has no published image" in log


def test_a_registry_error_fails_instead_of_skipping(tmp_path: Path) -> None:
    rc, out, log = _resolve_published(
        tmp_path, ["v0.110.0", "v0.111.0"], tree="0.111.1", registry_error="0.111.0"
    )
    assert rc != 0
    assert out == ""
    assert "Cannot tell whether the chart for v0.111.0 is published" in log


def test_a_real_release_without_a_usable_starting_point_fails(tmp_path: Path) -> None:
    # Above the floor, publishing without the upgrade-from-published check is not allowed.
    rc, out, log = _resolve_published(
        tmp_path,
        ["v0.110.0", "v0.111.0"],
        tree="0.112.0",
        release_tag="v0.112.0",
        missing_charts="0.110.0 0.111.0",
    )
    assert rc != 0
    assert out == ""
    assert "::error::No published" in log
