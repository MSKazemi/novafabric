"""Tests for scripts/compose_nova_smoke.py against a simulated Docker host.

The live run (the ``nova`` service of the source Compose file, built and started) is the
``nova`` job of ``compose-services.yml``. These tests pin what the script counts as a
failure, that it removes only its own objects, and that it never prints a secret.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "compose-services.yml"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


smoke = _load("compose_nova_smoke")
base = smoke.base

PASSWORD = "pg-generated-" + "0123456789abcdef"
TOKENS = {"dashboard": "d" * 43, "server": "s" * 43}
RUN_ID = "01MAKC52TECPANST2VDPGB60P1"


def _stack() -> dict[str, Any]:
    stack: dict[str, Any] = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    return stack


class FakeHost:
    """A Docker host with ``make``: records every command and answers like the real stack."""

    def __init__(self) -> None:
        self.stack = _stack()
        self.calls: list[tuple[str, ...]] = []
        self.containers = ["unrelated-container"]
        self.mode = ""
        self.make_rc = 0
        self.printed: str | None = None  # a token make prints instead of the right one
        self.accepts_any = False
        self.readyz = 200
        self.logs = "nova  | started\n"
        self.backup_rc = 0
        self.restore_says = "Restore complete — verification chain\npassed"
        self.restored_row = True
        self.marker = ""
        self.ports = {"4321/tcp": [{"HostIp": "127.0.0.1", "HostPort": "4321"}]}

    def _inspect(self, container: str) -> list[dict[str, Any]]:
        for name in smoke.SERVICES:
            service = self.stack["services"][name]
            if service["container_name"] != container:
                continue
            networks = {self.stack["networks"][n]["name"]: {} for n in service["networks"]}
            return [{
                "State": {"Status": "running", "Health": {"Status": "healthy"}},
                "HostConfig": {
                    "CapDrop": service["cap_drop"],
                    "CapAdd": service.get("cap_add"),
                    "SecurityOpt": service["security_opt"],
                    "ReadonlyRootfs": service["read_only"],
                },
                "NetworkSettings": {
                    "Ports": self.ports if name == "nova" else {}, "Networks": networks,
                },
            }]  # fmt: skip
        return []

    def run(self, cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        args = tuple(cmd)
        self.calls.append(args)
        done = base.Result(0, "", "")
        if args[1:2] == (str(base.BOOTSTRAP),):
            env = Path(args[3])
            env.write_text("".join(f"{n}={PASSWORD}\n" for n in base.SECRET_NAMES))
            env.chmod(0o600)
            return done
        if args[0] == "make":
            env_file = args[-1].split("--env-file ", 1)[1].split()[0]
            settings = base.read_env(Path(env_file))
            self.mode = settings["NOVA_MODE"]
            heading = smoke.MODES[self.mode][1]
            token = self.printed or TOKENS[self.mode]
            said = f"\n  {heading} http://localhost:4321\n  Token     : {token}  (hint)\n"
            return base.Result(self.make_rc, said, "")
        if args[:2] == ("docker", "ps"):
            return base.Result(0, "\n".join(self.containers), "")
        if args[:3] == ("docker", "network", "inspect"):
            return base.Result(0, json.dumps([{"Internal": True}]), "")
        if args[:2] == ("docker", "inspect"):
            return base.Result(0, json.dumps(self._inspect(args[-1])), "")
        if args[:3] == ("docker", "exec", smoke.SECOND_POSTGRES) and "psql" in args:
            return base.Result(0, f"{self.marker if self.restored_row else ''}\n", "")
        if args[:2] == ("docker", "compose"):
            assert args[2:4] == ("--project-name", smoke.PROJECT), args
            return self.compose(args[args.index("--env-file") + 2 :])
        assert args[:2] in {("docker", "network"), ("docker", "volume"), ("docker", "run"),
                            ("docker", "exec"), ("docker", "rm"), ("sudo", "-n")}, args  # fmt: skip
        return done

    def compose(self, sub: tuple[str, ...]) -> Any:
        if sub[0] == "config":
            return base.Result(0, json.dumps(self.stack), "")
        if sub[0] == "logs":
            return base.Result(0, self.logs, "")
        script = sub[-1]
        if sub[0] == "exec" and "cat" in sub:
            (mode,) = (m for m, (path, *_rest) in smoke.MODES.items() if path == script)
            return base.Result(0, TOKENS[mode] + "\n", "")
        if found := re.search(r"VALUES \('(\w+)'\)", script):
            self.marker = found.group(1)
        if script.startswith("nova capture"):
            return base.Result(0, f"run_id={RUN_ID}\n", "")
        if script.startswith("nova backup create"):
            return base.Result(self.backup_rc, "", "disk full" if self.backup_rc else "")
        if script == smoke.RESTORE_SCRIPT:
            return base.Result(0, self.restore_says, "")
        if script.startswith("find "):
            return base.Result(0, f"{smoke.RESTORED}/capsules/{RUN_ID}/capsule.yaml\n", "")
        return base.Result(0, "", "")

    def get(self, url: str, token: str | None) -> tuple[int, str]:
        if url.endswith("/livez"):
            return 200, ""
        if url.endswith("/readyz"):
            return self.readyz, '{"checks":{"disk_space":"fail"}}'
        assert url.endswith(smoke.MODES[self.mode][2])
        if token != TOKENS[self.mode] and not self.accepts_any:
            return 401, ""
        return 200, json.dumps({"runs": [{"run_id": RUN_ID}]})


def _run(host: FakeHost, tmp_path: Path, **kwargs: Any) -> tuple[int, list[str]]:
    lines: list[str] = []
    s = smoke.NovaSmoke(tmp_path / "work", run=host.run, get=host.get, out=lines.append,
                        sleep=lambda _s: None, sudo_chown=True, **kwargs)  # fmt: skip
    return s.run_all(), lines


def _failed(lines: list[str]) -> list[str]:
    return [line.split()[1] for line in lines if line.startswith("FAIL")]


def test_it_starts_the_one_service_the_other_smoke_leaves_out() -> None:
    built = {name for name, d in _stack()["services"].items() if "build" in d}
    assert built == set(smoke.SERVICES) - {"postgres"} == {"nova"}
    assert not built & set(base.SERVICES)


def test_a_working_stack_passes_in_both_modes_and_is_removed(tmp_path: Path) -> None:
    host = FakeHost()
    code, lines = _run(host, tmp_path)
    assert (code, lines[-1]) == (0, "all checks passed"), lines
    makes = [c for c in host.calls if c[0] == "make"]
    assert len(makes) == 2 and all("dev-up" in c for c in makes)
    names = {line.split()[1] for line in lines}
    assert {"dashboard-access", "server-access", "capture", "backup", "restore"} <= names
    removal = [c for c in host.calls if "rm" in c[:3] or "down" in c]
    assert removal[0] == ("docker", "rm", "-f", "-v", smoke.SECOND_POSTGRES)
    assert removal[1][-3:] == ("down", "-v", "--remove-orphans") and len(removal) == 2


@pytest.mark.parametrize(
    ("change", "failed"),
    [
        ({"make_rc": 2}, "dashboard-dev-up"),
        ({"printed": "o" * 43}, "dashboard-dev-up"),  # a token, but not the running mode's
        ({"accepts_any": True}, "dashboard-access"),
        ({"readyz": 503}, "dashboard-access"),
        ({"backup_rc": 1}, "backup"),
        ({"restore_says": "Restore stopped"}, "restore"),
        ({"restored_row": False}, "restore"),
    ],
)
def test_a_broken_stack_fails_and_is_removed(
    tmp_path: Path, change: dict[str, Any], failed: str
) -> None:
    host = FakeHost()
    vars(host).update(change)
    code, lines = _run(host, tmp_path)
    assert code == 1 and _failed(lines) == [failed], lines
    assert any("down" in c for c in host.calls)


def test_a_port_open_beyond_this_host_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.ports = {"4321/tcp": [{"HostIp": "0.0.0.0", "HostPort": "4321"}]}
    code, lines = _run(host, tmp_path)
    assert code == 1 and _failed(lines) == ["nova-dashboard", "nova-server"]


def test_a_secret_in_the_logs_fails_and_no_secret_is_printed(tmp_path: Path) -> None:
    host = FakeHost()
    host.logs = f"nova  | token {TOKENS['dashboard']}\n"
    code, lines = _run(host, tmp_path)
    assert code == 1 and "logs-dashboard" in _failed(lines)
    host = FakeHost()
    host.make_rc = 2  # the output with the token is shown to explain the failure
    _code, more = _run(host, tmp_path / "again")
    shown = "\n".join(lines + more)
    assert not any(secret in shown for secret in (*TOKENS.values(), PASSWORD))


@pytest.mark.parametrize("name", ["novafabric-serve", smoke.SECOND_POSTGRES])
def test_a_host_with_such_a_container_is_left_alone(tmp_path: Path, name: str) -> None:
    host = FakeHost()
    host.containers.append(name)
    code, lines = _run(host, tmp_path)
    assert code == 1 and _failed(lines) == ["clean-host"]
    assert not any(c[0] == "make" or "down" in c or "rm" in c for c in host.calls)


@pytest.mark.skipif(os.getuid() == smoke.CONTAINER_UID, reason="needs no chown here")
def test_another_user_is_told_about_the_chown(tmp_path: Path) -> None:
    lines: list[str] = []
    s = smoke.NovaSmoke(tmp_path / "work", run=FakeHost().run, out=lines.append)
    assert s.run_all() == 1 and "--sudo-chown" in lines[0] + lines[1]


def test_the_restore_leaves_every_live_place_alone() -> None:
    """Each path or DSN the Compose file sets for ``nova`` is moved before the restore."""
    environment = _stack()["services"]["nova"]["environment"]
    live = {k for k, v in environment.items() if "/data/nova" in str(v) or "@postgres" in str(v)}
    live |= {"NOVAFABRIC_CAPSULE_DIR"}
    moved = set(re.findall(r"\b(NOVA\w+)=", smoke.RESTORE_SCRIPT))
    assert live - {"TMPDIR"} <= moved
    assert "NOVA_DSN" in moved


def test_the_job_runs_the_script_with_read_only_rights_and_a_limit() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["nova"]
    assert workflow["permissions"] == {"contents": "read"} and "permissions" not in job
    assert job["timeout-minutes"] * 60 > smoke.BUILD_TIMEOUT + 600
    assert "github.repository ==" in job["if"]
    assert "scripts/compose_nova_smoke.py" in job["steps"][-1]["run"]
    for event in ("push", "pull_request"):
        paths = set(workflow[True][event]["paths"])  # YAML reads `on` as true
        assert {"Makefile", "deploy/docker/Dockerfile", "deploy/docker/entrypoint.sh",
                "scripts/compose_nova_smoke.py"} <= paths  # fmt: skip
        assert all((REPO_ROOT / p).is_file() for p in paths)
