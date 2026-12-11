"""The Compose-bundle-on-Compute-Engine steps stay safe to copy (#241).

The steps in ``docs/ops/infrastructure-as-code.md`` are manual and have never run on a VM, so
these tests check what can be checked offline: the bundle is verified before it is unpacked,
Docker is pointed at the data disk before it is installed, the signer matches the installation
guide, and the real-provider gate keeps its approval and cleanup text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "ops" / "infrastructure-as-code.md"
INSTALL = REPO / "docs" / "installation.md"
MODULE = REPO / "deploy" / "iac" / "modules" / "novafabric-single-host"
RUNBOOK = "Compose release bundle on the Compute Engine VM (experimental, not tested)"
GATE = "Real-provider test gate"


def _section(title: str) -> str:
    text = PAGE.read_text(encoding="utf-8")
    start = text.index(f"\n## {title}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else None]


def _commands(section: str) -> str:
    """The fenced shell blocks only: prose may name a command without running it."""
    return "\n".join(re.findall(r"^```bash\n(.*?)^```", section, re.M | re.S))


def _out_of_order(commands: str, steps: tuple[str, ...]) -> list[str]:
    """The steps that are missing, or come before the step listed ahead of them."""
    bad: list[str] = []
    position = 0
    for step in steps:
        found = commands.find(step, position)
        if found == -1:
            bad.append(step)
        else:
            position = found + len(step)
    return bad


ORDER = (
    "cosign verify-blob",
    'sha256sum "novafabric-compose-$V.tar.gz" >',
    'sha256sum -c "novafabric-compose-$V.sha256"',
    "mountpoint /var/lib/novafabric",
    "systemctl disable --now novafabric",
    "/etc/docker/daemon.json",
    "apt-get install -y docker.io",
    "tar -xzf",
    "sha256sum -c SHA256SUMS",
)


def test_the_bundle_is_verified_and_docker_configured_before_use() -> None:
    assert _out_of_order(_commands(_section(RUNBOOK)), ORDER) == []


@pytest.mark.parametrize("step", ["cosign verify-blob", "/etc/docker/daemon.json"])
def test_the_order_check_rejects_a_step_moved_to_the_end(step: str) -> None:
    commands = _commands(_section(RUNBOOK))
    moved = commands.replace(step, "") + "\n" + step
    assert _out_of_order(moved, ORDER)


def test_the_docker_data_root_is_on_the_modules_data_mount() -> None:
    main = (MODULE / "main.tf").read_text(encoding="utf-8")
    match = re.search(r'^\s*state_dir\s*=\s*"([^"]+)"', main, re.M)
    assert match
    state_dir = match.group(1)
    line = re.search(r"echo '(\{.*?\})' \| sudo tee /etc/docker/daemon.json", _section(RUNBOOK))
    assert line
    assert json.loads(line.group(1))["data-root"].startswith(state_dir + "/")
    assert f"RequiresMountsFor={state_dir}" in _section(RUNBOOK)


def test_the_signer_is_the_one_the_installation_guide_names() -> None:
    pattern = r"--certificate-identity (https://\S+/verify-release\.yml@\S+)"
    documented = set(re.findall(pattern, INSTALL.read_text(encoding="utf-8")))
    used = set(re.findall(pattern, _section(RUNBOOK)))
    assert used and used <= documented


def test_no_command_deletes_volumes_or_publishes_the_dashboard() -> None:
    commands = _commands(_section(RUNBOOK)) + _commands(_section(GATE))
    assert "down -v" not in commands
    assert "0.0.0.0" not in commands


def test_the_gate_needs_approval_and_lists_the_cleanup() -> None:
    gate = _section(GATE)
    assert "separate" in gate and "approval **before**" in gate
    commands = _commands(gate)
    assert "tofu destroy" in commands
    for listing in ("instances list", "disks list", "firewall-rules list"):
        assert f"gcloud compute {listing}" in commands
