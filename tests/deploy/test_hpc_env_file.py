"""The Slurm prolog and epilog read the settings the Ansible playbook writes.

Slurm gives these scripts none of an operator's variables, so settings that are
written to a file no script reads are ignored.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import _fake_logger
import pytest
import yaml

HPC = Path(__file__).resolve().parents[2] / "deploy" / "hpc"


def _run(script: str, tmp_path: Path, env_file: Path) -> subprocess.CompletedProcess[str]:
    _fake_logger.install(tmp_path / "bin")
    env = {
        "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
        "HOME": os.fspath(tmp_path),
        "SLURM_JOB_ID": "4242",
        "SLURM_JOB_UID": str(os.getuid()),
        "NOVAFABRIC_ENV_FILE": os.fspath(env_file),
        # A file that sets the base wins; without one, the default is outside the test.
        "NOVAFABRIC_SPOOL_BASE": os.fspath(tmp_path / "default"),
    }
    return subprocess.run(
        ["sh", os.fspath(HPC / script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_prolog_uses_the_settings_in_the_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    env_file.write_text(
        f"NOVAFABRIC_SPOOL_BASE='{tmp_path}/spool'\nNOVAFABRIC_CLUSTER_ID='cluster-a'\n",
        encoding="utf-8",
    )
    result = _run("prolog.sh", tmp_path, env_file)
    assert result.returncode == 0, result.stderr
    conf = (tmp_path / "spool" / "4242.conf").read_text(encoding="utf-8")
    assert "cluster_id=cluster-a" in conf


def test_epilog_uses_the_settings_in_the_env_file(tmp_path: Path) -> None:
    spool = tmp_path / "spool" / "4242"
    spool.mkdir(parents=True)
    spool.parent.chmod(0o755)
    env_file = tmp_path / "env"
    env_file.write_text(f"NOVAFABRIC_SPOOL_BASE='{tmp_path}/spool'\n", encoding="utf-8")
    result = _run("epilog.sh", tmp_path, env_file)
    assert result.returncode == 0, result.stderr
    # With no nats CLI or forwarder on PATH the epilog logs that next to the spool.
    assert (tmp_path / "spool" / "4242.epilog.log").is_file()


@pytest.mark.parametrize("script", ["prolog.sh", "epilog.sh"])
def test_a_broken_env_file_does_not_fail_the_job(tmp_path: Path, script: str) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("NOVAFABRIC_CLUSTER_ID='unterminated\n", encoding="utf-8")
    result = _run(script, tmp_path, env_file)
    assert result.returncode == 0, result.stderr
    assert "not reading it" in result.stderr
    assert "not reading it" in (tmp_path / "bin" / "syslog").read_text(encoding="utf-8")


def test_playbook_writes_the_env_file_without_a_missing_template() -> None:
    plays = yaml.safe_load((HPC / "ansible" / "install.yml").read_text(encoding="utf-8"))
    tasks = [task for play in plays for task in play["tasks"]]
    for task in tasks:
        template = task.get("ansible.builtin.template")
        if template:
            assert (HPC / "ansible" / template["src"]).is_file(), template["src"]
    written = [
        task["ansible.builtin.copy"]
        for task in tasks
        if task.get("ansible.builtin.copy", {}).get("dest", "").endswith("/env")
    ]
    assert len(written) == 1
    assert "NOVAFABRIC_HUB_ADDRESS=" in written[0]["content"]
    # Any user can create a name in /tmp before the prolog does.
    assert "NOVAFABRIC_SPOOL_BASE=/var/spool/novafabric-jobs\n" in written[0]["content"]


def test_readme_epilog_wrapper_runs_the_installed_script() -> None:
    """A wrapper that execs a missing file makes Slurm drain the node."""
    readme = (HPC / "README.md").read_text(encoding="utf-8")
    installed = re.search(r"^Epilog=(\S+epilog\.sh)$", readme, re.MULTILINE)
    assert installed
    assert re.findall(r"^exec (\S+epilog\.sh)$", readme, re.MULTILINE) == [installed.group(1)]
