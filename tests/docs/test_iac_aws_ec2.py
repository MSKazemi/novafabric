"""The AWS EC2 path: least-privilege role, Compose bootstrap, cost estimate and runbook (#239).

Nothing here reaches a cloud. The bootstrap script runs against stand-ins for ``docker``,
``systemctl``, ``apt-get``, ``mountpoint``, ``chown`` and ``id``; the HCL is checked as text
(``iac-validate.yml`` runs the authoritative ``tofu validate`` and mock-provider tests).
"""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
AWS = REPO / "deploy" / "iac" / "examples" / "aws-ec2"
SCRIPT = REPO / "deploy" / "iac" / "compose-bootstrap.sh"
CALCULATOR = REPO / "scripts" / "aws_ec2_cost_estimate.py"
PAGE = REPO / "docs" / "ops" / "aws-ec2.md"

SESSION_ACTIONS = {
    "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---- IAM role -----------------------------------------------------------------


def test_the_session_manager_role_is_opt_in_and_least_privilege() -> None:
    variables = _read(AWS / "variables.tf")
    block = re.search(r'^variable "enable_session_manager" \{\n(.*?)^\}', variables, re.M | re.S)
    assert block and re.search(r"^\s*default\s*=\s*false\s*$", block.group(1), re.M)
    main = _read(AWS / "main.tf")
    assert set(re.findall(r'"((?:ssm|ssmmessages|ec2|ec2messages|s3|iam|kms|logs):[\w*]+)"', main)) == (
        SESSION_ACTIONS
    )
    assert "aws_iam_role_policy_attachment" not in main and "managed_policy_arns" not in main
    for kind in ("aws_iam_role", "aws_iam_role_policy", "aws_iam_instance_profile"):
        resource = re.search(rf'^resource "{kind}" "session_manager" \{{\n(.*?)^\}}', main, re.M | re.S)
        assert resource, kind
        assert "count = var.enable_session_manager ? 1 : 0" in resource.group(1), kind


def test_a_second_instance_profile_is_refused_not_silently_dropped() -> None:
    main = _read(AWS / "main.tf")
    assert "precondition" in main
    assert "var.iam_instance_profile == null || !var.enable_session_manager" in main
    tests = "\n".join(_read(p) for p in (AWS / "tests").glob("*.tftest.hcl"))
    assert "expect_failures = [aws_instance.server]" in tests


# ---- Compose bootstrap ---------------------------------------------------------

STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$CALLS"
"""
STUBS = {
    "id": 'if [ "$1" = -u ]; then echo "${FAKE_UID:-0}"; fi\n',
    "mountpoint": 'exit "${FAKE_NOT_MOUNTED:-0}"\n',
    "systemctl": "exit 0\n",
    "apt-get": "exit 0\n",
    "chown": "exit 0\n",
    "docker": 'if [ "$1" = info ]; then echo "$NOVA_STATE_DIR/docker"; fi\n',
}


@pytest.fixture
def host(tmp_path: Path) -> Path:
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, body in STUBS.items():
        (stubs / name).write_text(STUB + body)
        (stubs / name).chmod(0o755)
    (tmp_path / "state").mkdir()
    (tmp_path / "etc").mkdir()
    return tmp_path


def _bundle(directory: Path, version: str = "1.2.3", *, tamper: bool = False) -> tuple[Path, str]:
    root = f"novafabric-compose-{version}"
    files = {
        "compose.yaml": b"name: novafabric\n",
        "compose_preflight.py": b"import os\nopen(os.environ['CALLS'], 'a').write('preflight\\n')\n",
    }
    sums = "".join(f"{hashlib.sha256(data).hexdigest()}  {n}\n" for n, data in files.items())
    if tamper:
        files["compose.yaml"] = b"name: other\n"
    files["SHA256SUMS"] = sums.encode()
    archive = directory / f"{root}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()


def _run(host: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{host / 'bin'}:/usr/bin:/bin",
            "CALLS": str(host / "calls"),
            "NOVA_STATE_DIR": str(host / "state"),
            "NOVA_ETC_DIR": str(host / "etc"),
            **env,
        },
    )


def _calls(host: Path) -> list[str]:
    log = host / "calls"
    return log.read_text().splitlines() if log.exists() else []


def _untouched(host: Path) -> None:
    assert not list((host / "etc").iterdir())
    assert not list((host / "state").iterdir())
    assert not any(c.startswith(("systemctl", "apt-get", "docker")) for c in _calls(host))


def test_the_bootstrap_script_is_executable_and_fails_fast() -> None:
    assert SCRIPT.stat().st_mode & 0o111
    assert "set -euo pipefail" in _read(SCRIPT)


def test_bootstrap_installs_in_a_safe_order(host: Path) -> None:
    bundle, digest = _bundle(host)
    result = _run(host, str(bundle), digest)
    assert result.returncode == 0, result.stderr
    calls = _calls(host)

    def first(prefix: str) -> int:
        return next(i for i, c in enumerate(calls) if c.startswith(prefix))

    assert (
        first("mountpoint")
        < first("systemctl disable --now novafabric")
        < first("apt-get install")
        < first("preflight")
        < first("docker compose pull")
        < first("docker compose up -d --wait")
    )
    state = host / "state"
    assert f'"data-root": "{state}/docker"' in (host / "etc/docker/daemon.json").read_text()
    drop_in = host / "etc/systemd/system/docker.service.d/data-disk.conf"
    assert f"RequiresMountsFor={state}" in drop_in.read_text()
    env = state / "compose/novafabric-compose-1.2.3/.env"
    assert env.stat().st_mode & 0o777 == 0o600
    text = env.read_text()
    assert re.search(r"^NOVA_POSTGRES_PASSWORD=[0-9a-f]{64}$", text, re.M)
    assert f"NOVA_DATA_DIR={state}/compose/data\n" in text
    password = text.split("NOVA_POSTGRES_PASSWORD=")[1].split()[0]
    assert password not in result.stdout + result.stderr + "\n".join(calls)


def test_a_rerun_keeps_the_password(host: Path) -> None:
    bundle, digest = _bundle(host)
    assert _run(host, str(bundle), digest).returncode == 0
    env = host / "state/compose/novafabric-compose-1.2.3/.env"
    before = env.read_text()
    again = _run(host, str(bundle), digest)
    assert again.returncode == 0, again.stderr
    assert env.read_text() == before


def test_a_different_installed_version_is_not_upgraded_in_place(host: Path) -> None:
    assert _run(host, *map(str, _bundle(host))).returncode == 0
    newer, digest = _bundle(host, "1.3.0")
    result = _run(host, str(newer), digest)
    assert result.returncode != 0 and "Upgrade" in result.stderr
    assert not (host / "state/compose/novafabric-compose-1.3.0").exists()


@pytest.mark.parametrize(
    "case",
    ["wrong digest", "no digest", "not root", "not mounted", "other daemon.json", "bad name"],
)
def test_bootstrap_refuses_before_changing_anything(host: Path, case: str) -> None:
    bundle, digest = _bundle(host)
    args, env = [str(bundle), digest], {}
    if case == "wrong digest":
        args[1] = "0" * 64
    elif case == "no digest":
        args = [str(bundle)]
    elif case == "not root":
        env["FAKE_UID"] = "1000"
    elif case == "not mounted":
        env["FAKE_NOT_MOUNTED"] = "1"
    elif case == "bad name":
        args[0] = str(bundle.rename(host / "bundle.tar.gz"))
    else:
        (host / "etc/docker").mkdir()
        (host / "etc/docker/daemon.json").write_text('{"log-driver": "journald"}\n')
    result = _run(host, *args, **env)
    assert result.returncode != 0 and result.stderr.strip()
    if case == "other daemon.json":
        assert (host / "etc/docker/daemon.json").read_text() == '{"log-driver": "journald"}\n'
        assert not list((host / "state").iterdir())
        assert not any(c.startswith(("systemctl", "apt-get")) for c in _calls(host))
    else:
        _untouched(host)


def test_a_bundle_whose_files_do_not_match_its_sums_is_not_started(host: Path) -> None:
    bundle, digest = _bundle(host, tamper=True)
    result = _run(host, str(bundle), digest)
    assert result.returncode != 0
    assert not any(c.startswith("docker compose") for c in _calls(host))


# ---- cost estimate -------------------------------------------------------------

RATES = ("--instance-hourly", "0.10", "--gp3-gb-month", "0.10")


def _estimate(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CALCULATOR), *args], capture_output=True, text=True
    )


def test_the_estimate_adds_the_lines_it_prints() -> None:
    result = _estimate(*RATES)
    assert result.returncode == 0, result.stderr
    # 730 h x 0.10 + (20 + 50) GiB x 0.10
    assert re.search(r"^total per month\s+80\.00$", result.stdout, re.M)
    assert "not a quote" in result.stdout and "no free tier" in result.stdout


def test_a_stopped_instance_still_pays_for_its_disks() -> None:
    result = _estimate(*RATES, "--hours", "0")
    assert re.search(r"^total per month\s+7\.00$", result.stdout, re.M), result.stdout


def test_optional_items_are_counted_and_a_budget_is_enforced() -> None:
    args = (
        *RATES,
        *("--public-ipv4-hourly", "0.01", "--nat-hourly", "0.05", "--nat-gb", "10"),
        *("--nat-per-gb", "0.05", "--snapshot-gb", "100", "--snapshot-gb-month", "0.05"),
    )
    # 80 + 7.30 + 36.50 + 0.50 + 5.00
    over = _estimate(*args, "--budget", "100")
    assert over.returncode == 1, over.stdout
    assert re.search(r"^total per month\s+129\.30$", over.stdout, re.M)
    assert "over budget" in over.stdout
    assert _estimate(*args, "--budget", "129.30").returncode == 0


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("--instance-hourly", "0.10"),
        (*RATES, "--hours", "-1"),
        (*RATES, "--hours", "745"),
        ("--instance-hourly", "nan", "--gp3-gb-month", "0.1"),
        (*RATES, "--nat-gb", "10"),
        (*RATES, "--snapshot-gb", "10"),
    ],
)
def test_bad_or_missing_rates_are_refused(args: tuple[str, ...]) -> None:
    result = _estimate(*args)
    assert result.returncode == 2 and result.stderr


def test_the_disk_defaults_are_the_examples_own() -> None:
    variables = _read(AWS / "variables.tf")
    script = _read(CALCULATOR)
    for name, option in (("os_disk_gib", "--os-disk-gib"), ("disk_gib", "--disk-gib")):
        default = re.search(
            rf'^variable "{name}" \{{\n.*?default\s*=\s*(\d+)', variables, re.M | re.S
        )
        assert default
        assert re.search(rf'"{option}".*?default=Decimal\({default.group(1)}\)', script), option


# ---- runbook -------------------------------------------------------------------


@pytest.mark.parametrize(
    "heading",
    [
        "Network prerequisites",
        "Compose release bundle on the instance",
        "TLS and public exposure",
        "Storage persistence and backup",
        "Audit checks",
        "Cost estimate and budget risk",
        "Real-provider test and teardown record",
    ],
)
def test_the_runbook_covers(heading: str) -> None:
    assert f"\n## {heading}\n" in _read(PAGE)


def test_the_runbook_says_what_has_not_run_and_promises_no_free_tier() -> None:
    page = _read(PAGE)
    assert "**Status: experimental, not verified on AWS.**" in page
    assert "no free tier" in page.lower()
    assert "compose-bootstrap.sh" in page and "aws_ec2_cost_estimate.py" in page
    for command in ("describe-instances", "describe-volumes", "list-roles", "list-instance-profiles"):
        assert command in page, command


def test_the_runbook_is_linked() -> None:
    assert "(aws-ec2.md)" in _read(REPO / "docs/ops/infrastructure-as-code.md")
    assert "(ops/aws-ec2.md)" in _read(REPO / "docs/README.md")
    assert "docs/ops/aws-ec2.md" in _read(AWS / "README.md")
