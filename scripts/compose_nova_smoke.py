#!/usr/bin/env python3
"""Build and start NovaFabric from the source Compose file, as a user does, and check it.

``compose_services_smoke.py`` starts the optional services beside it and
``compose_bundle_smoke.py`` the release bundle. Nothing started the ``nova`` service
of ``deploy/docker/docker-compose.yml`` itself, and it had broken unseen: ``NOVA_MODE``
in ``.env`` never reached it, ``make dev-up`` said ready while it kept failing at start,
and ``nova restore`` from the image could not write to the stack's own PostgreSQL.

Under a project name of its own, on a host without the stack, this script:

1. writes the secrets with ``scripts/compose_bootstrap.py`` to a ``.env`` in
   ``--workdir`` (never ``deploy/docker/.env``) and creates the data directory there;
2. for ``NOVA_MODE=dashboard``, then ``server``: runs ``make dev-up``, which builds the
   image, starts PostgreSQL and ``nova``, waits for an answer and prints a token;
3. in each mode checks that both containers are healthy and hardened as the file says,
   with only ``127.0.0.1:4321`` published; that ``/livez`` and ``/readyz`` answer 200;
   that the API refuses no token and, in server mode, the dashboard's token; that the
   printed token is the running mode's and works; that the logs hold no secret and no
   permission error;
4. in dashboard mode records a run in the container and finds it in the run list;
5. runs ``nova backup create --profile pg`` and ``nova backup verify`` in the container;
6. starts a second, empty PostgreSQL from the stack's image and runs ``nova restore``
   into it and into an empty home; the row and the run recorded before must be there;
7. removes its containers and volumes (unless ``--keep``), also after a failure, Ctrl-C
   or SIGTERM. The built image, the build cache and ``--workdir`` stay.

The container runs as uid 1000. For any other user pass ``--sudo-chown``: it gives the
data directory to uid 1000 with ``sudo``, as the installation guide says to.

Prints one ``PASS``/``FAIL`` line per check and exits 1 when any check fails. Needs
Docker with the Compose plugin and ``make``; standard library only. Usage::

    python3 scripts/compose_nova_smoke.py --workdir /tmp/nova-smoke [--sudo-chown] [--keep]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shlex
import signal
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType


def _load(name: str) -> ModuleType:
    """The sibling script *name*: ``python3 -I`` leaves this folder out of ``sys.path``."""
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


base = _load("compose_services_smoke")

PROJECT = "novafabric-nova-smoke"
SERVICES = ("postgres", "nova")
#: The database the backup is restored into. Not a Compose service.
SECOND_POSTGRES = "novafabric-nova-smoke-restore"
CONTAINER_UID = 1000
PORT = 4321
URL = f"http://127.0.0.1:{PORT}"
BUILD_TIMEOUT = 1200

#: What each mode names its token file, prints with ``make dev-up`` and guards.
MODES = {
    "dashboard": ("/data/nova/.serve-token", "Dashboard :", "/api/runs"),
    "server": ("/data/nova/.server-token", "Server    :", "/v0/version"),
}
MARKER_TABLE = "nova_smoke_marker"
BACKUP_SET = "/data/nova/tmp/nova-smoke-set.tar.gz"
RESTORED = "/data/nova/tmp/nova-smoke-restored"
_RUN_ID = re.compile(r"run_id=([0-9A-Z]{26})")

#: Every path the running container's environment sets is moved, so nothing live is touched.
#: The DSN is derived in the container: it holds the password.
RESTORE_SCRIPT = f"""set -e
mkdir -p {RESTORED}/home {RESTORED}/audit
export NOVAFABRIC_HOME={RESTORED}/home
export NOVAFABRIC_CAPSULE_DIR={RESTORED}/capsules
export NOVAFABRIC_AUDIT_LOG_PATH={RESTORED}/audit/audit.jsonl
export NOVAFABRIC_KEYRING_DIR={RESTORED}/keyring
export NOVAFABRIC_VIEWS_DIR={RESTORED}/views
NOVA_DSN=$(printf %s "$NOVAFABRIC_POSTGRES_DSN" | sed 's/@postgres:/@{SECOND_POSTGRES}:/')
export NOVA_DSN NOVAFABRIC_POSTGRES_DSN="$NOVA_DSN" NOVAFABRIC_METADATA_DSN="$NOVA_DSN"
nova restore {BACKUP_SET} --home {RESTORED}/home"""

Http = Callable[[str, "str | None"], "tuple[int, str]"]


def http_get(url: str, token: str | None = None) -> tuple[int, str]:
    request = urllib.request.Request(url)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:  # noqa: S310 - loopback only
            return resp.status, resp.read(1_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


@dataclass
class NovaSmoke(base.Smoke):  # type: ignore[name-defined, misc]
    project: str = PROJECT
    profiles: tuple[str, ...] = ()
    services: tuple[str, ...] = SERVICES
    get: Http = http_get
    sudo_chown: bool = False
    sleep: Callable[[float], None] = time.sleep
    tokens: dict[str, str] = field(default_factory=dict)  # mode -> token
    second_started: bool = False
    run_id: str = ""

    def __post_init__(self) -> None:
        self.probe = self.answers

    def answers(self, _cport: str, port: int) -> str | None:
        """The one published port is nova's: Docker's proxy alone would accept a connection."""
        status, _ = self.get(f"http://127.0.0.1:{port}/livez", None)
        return None if status == 200 else f"127.0.0.1:{port}/livez answered {status}"

    # --- steps -----------------------------------------------------------------

    def refuse_existing(self) -> None:
        self.containers["(restore)"] = SECOND_POSTGRES
        try:
            super().refuse_existing()
        finally:
            del self.containers["(restore)"]

    def data_dir(self) -> None:
        data = self.workdir / "data"
        for sub in ("capsules", "nova"):
            (data / sub).mkdir(parents=True)
        with self.env_file.open("a", encoding="utf-8") as fh:
            fh.write(f"\nNOVA_DATA_DIR={data}\n")
        if os.getuid() != CONTAINER_UID:
            if not self.sudo_chown:
                self.fatal("data-dir", f"the container runs as uid {CONTAINER_UID} and you are "
                           f"uid {os.getuid()}: pass --sudo-chown")  # fmt: skip
            owner = f"{CONTAINER_UID}:{CONTAINER_UID}"
            res = self.run(["sudo", "-n", "chown", "-R", owner, str(data)], self.workdir, 60)
            if res.returncode != 0:
                self.fatal("data-dir", f"sudo chown exited {res.returncode}: {res.stderr.strip()}")
        self.ok("data-dir", f"{data}, writable by uid {CONTAINER_UID}")

    def dev_up(self, mode: str) -> str:
        """``make dev-up`` in *mode*, as the operator guide says; returns the printed token."""
        name = f"{mode}-dev-up"
        lines = self.env_file.read_text(encoding="utf-8").splitlines()
        kept = [line for line in lines if not line.startswith("NOVA_MODE=")]
        self.env_file.write_text("\n".join([*kept, f"NOVA_MODE={mode}", ""]), encoding="utf-8")
        self.started = True
        res = self.run(
            ["make", "--no-print-directory", "dev-up",
             f"COMPOSE={shlex.join(self.compose_command())}"],
            base.REPO_ROOT, BUILD_TIMEOUT,
        )  # fmt: skip
        token_file, heading, _path = MODES[mode]
        printed = re.search(r"^  Token     : (\S+)", res.stdout, re.MULTILINE)
        if printed:
            self.secret_values[f"the {mode} token"] = printed.group(1)
        if res.returncode != 0:
            self.show_state()
            tail = " | ".join((res.stdout + res.stderr).strip().splitlines()[-5:])
            self.fatal(name, f"make dev-up exited {res.returncode}: {tail}")
        kept_token = str(self.must(name, "exec", "-T", "nova", "cat", token_file).stdout).strip()
        if printed is None or len(kept_token) < 32 or printed.group(1) != kept_token:
            self.fatal(name, f"make dev-up did not print the token in {token_file}")
        if heading not in res.stdout:
            self.fatal(name, f"make dev-up did not print a '{heading.split()[0]}' line")
        self.tokens[mode] = kept_token
        self.ok(name, f"built, answering, and the token of {token_file} is printed")
        return kept_token

    def access(self, mode: str, token: str) -> None:
        name = f"{mode}-access"
        for path in ("/livez", "/readyz"):
            status, body = self.get(URL + path, None)
            if status != 200:
                self.fatal(name, f"GET {path} answered {status}: {body[:200]}")
        path = MODES[mode][2]
        others = {f"the {m} token": t for m, t in self.tokens.items() if m != mode}
        refused = {"no token": None, "a wrong token": "x" + token[1:] + "x", **others}
        for what, value in refused.items():
            status, _ = self.get(URL + path, value)
            if status != 401:
                self.fatal(name, f"GET {path} with {what} answered {status}, not 401")
        status, _ = self.get(URL + path, token)
        if status != 200:
            self.fatal(name, f"GET {path} with the printed token answered {status}")
        self.ok(name, f"/livez /readyz 200; {path} 401 with {', '.join(refused)}, 200 with its own")

    def in_nova(self, name: str, script: str, timeout: int = 300) -> str:
        res = self.compose("exec", "-T", "nova", "sh", "-c", script, timeout=timeout)
        if res.returncode != 0:
            tail = " | ".join((res.stdout + res.stderr).strip().splitlines()[-12:])
            self.fatal(name, f"exited {res.returncode}: {tail}")
        return str(res.stdout + res.stderr)

    def record(self, token: str) -> None:
        match = _RUN_ID.search(self.in_nova("capture", "nova capture -- python -c 'print(42)'"))
        self.run_id = match.group(1) if match else ""
        if not self.run_id:
            self.fatal("capture", "nova capture printed no run_id")
        listed: set[str] = set()
        for _ in range(30):  # the dashboard indexes new runs every few seconds
            status, body = self.get(f"{URL}/api/runs", token)
            try:
                listed = {r.get("run_id") for r in json.loads(body).get("runs", [])}
            except (ValueError, AttributeError):
                listed = set()
            if self.run_id in listed:
                break
            self.sleep(1)
        else:
            self.fatal("capture", f"run {self.run_id} is not in GET /api/runs ({status})")
        self.ok("capture", f"run {self.run_id} recorded in the container and listed")

    def backup(self) -> None:
        sql = (f"CREATE TABLE {MARKER_TABLE} (marker text); "
               f"INSERT INTO {MARKER_TABLE} VALUES ('{self.marker}')")  # fmt: skip
        self.must("backup", "exec", "-T", "postgres", "psql", "-U", "nova", "-d", "nova",
                  "-v", "ON_ERROR_STOP=1", "-qc", sql)  # fmt: skip
        self.in_nova("backup", f"nova backup create --profile pg -o {BACKUP_SET}")
        self.in_nova("backup", f"nova backup verify {BACKUP_SET}")
        self.ok("backup", "nova backup create --profile pg, then nova backup verify")

    def second_postgres(self) -> None:
        shown = self.must("second-postgres", "config", "--format", "json")
        image = json.loads(shown.stdout)["services"]["postgres"]["image"]
        env = self.workdir / "restore.env"
        password = self.secret_values["NOVA_POSTGRES_PASSWORD"]
        fd = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"POSTGRES_USER=nova\nPOSTGRES_DB=nova\nPOSTGRES_PASSWORD={password}\n")
        self.second_started = True
        res = self.run(
            ["docker", "run", "-d", "--name", SECOND_POSTGRES, "--env-file", str(env),
             "--network", self.networks[base.INTERNAL_NETWORK],
             "--tmpfs", "/var/lib/postgresql/data", image],
            self.workdir, 120,
        )  # fmt: skip
        if res.returncode != 0:
            self.fatal("second-postgres", f"docker run exited {res.returncode}: {res.stderr}")
        for _ in range(60):
            # Over TCP: a new server first runs on its socket only, to set itself up.
            ready = self.run(["docker", "exec", SECOND_POSTGRES, "pg_isready", "-q",
                              "-h", "127.0.0.1", "-U", "nova"], self.workdir, 30)  # fmt: skip
            if ready.returncode == 0:
                break
            self.sleep(1)
        else:
            self.fatal("second-postgres", "did not accept connections")
        self.ok("second-postgres", f"empty, from {image.split('@')[0]}")

    def restore(self) -> None:
        said = self.in_nova("restore", RESTORE_SCRIPT, timeout=600)
        if "verification chain passed" not in " ".join(said.split()):
            self.fatal("restore", "nova restore did not say its verification chain passed")
        back = self.run(
            ["docker", "exec", SECOND_POSTGRES, "psql", "-U", "nova", "-d", "nova",
             "-tAc", f"SELECT marker FROM {MARKER_TABLE}"],
            self.workdir, 60,
        )  # fmt: skip
        if back.stdout.strip() != self.marker:
            self.fatal("restore", "the row written before the backup is not in the new database")
        found = self.in_nova("restore", f"find {RESTORED} -name capsule.yaml")
        if f"/{self.run_id}/capsule.yaml" not in found:
            self.fatal("restore", f"run {self.run_id} is not in the restored store")
        self.ok("restore", "the row and the run are in a new database and a new home")

    def steps(self) -> None:
        self.bootstrap()
        self.data_dir()
        self.config()
        self.refuse_existing()
        for mode in MODES:
            token = self.dev_up(mode)
            self.up(f"{mode}-healthy")
            self.inspect(f"-{mode}")
            self.access(mode, token)
            if mode == "dashboard":
                self.record(token)
            self.logs(f"-{mode}")
        self.backup()
        self.second_postgres()
        self.restore()
        self.logs("-end")

    def teardown(self) -> None:
        if self.second_started and self.keep:
            self.out(f"kept: container {SECOND_POSTGRES}; first run docker rm -f {SECOND_POSTGRES}")
        elif self.second_started:
            # Before `down`: it is on the stack's network.
            held = base._hold_signals()
            try:
                res = self.run(["docker", "rm", "-f", "-v", SECOND_POSTGRES], self.workdir, 120)
            finally:
                base._restore_signals(held)
            if res.returncode != 0:
                self.fail("teardown-second", f"docker rm exited {res.returncode}: {res.stderr}")
        super().teardown()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--workdir", required=True, type=Path, help="an empty or new directory")
    chown_help = f"give the data directory to uid {CONTAINER_UID} with sudo"
    parser.add_argument("--sudo-chown", action="store_true", help=chown_help)
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--wait-timeout", type=int, default=180, help="seconds for up --wait")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, base._on_sigterm)
    return int(
        NovaSmoke(args.workdir.resolve(), keep=args.keep, wait_timeout=args.wait_timeout,
                  sudo_chown=args.sudo_chown).run_all()
    )  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main())
