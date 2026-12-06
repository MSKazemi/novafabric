#!/usr/bin/env python3
"""Deploy a Compose release bundle on this host and check it end to end.

Runs the install steps of the bundle's README against the archive as shipped,
then checks what an operator relies on:

1. unpack the archive (no links, no paths outside one top directory) and
   verify ``SHA256SUMS``;
2. write ``.env`` with a random password (mode 0600) and the data directory;
3. run the bundle's ``compose_preflight.py`` and ``docker compose config``;
4. ``docker compose pull`` and ``up --wait``;
5. the only published port is the dashboard's, on 127.0.0.1; ``/livez`` and
   ``/readyz`` answer; ``/api/runs`` refuses no token and a wrong token and
   accepts the token from ``/data/nova/.serve-token``;
6. no startup error (a read-only filesystem, permission or disk-full error, a
   component that failed to mount, a traceback) and neither the token nor the password appears in
   ``docker compose logs``
   (checked again after each restart). Releases up to 0.110.0 print the
   dashboard URL with its token when stdout is not a terminal, so for them a
   token in the logs is a ``WARN``; from the next release on it fails;
7. evidence: ``nova seal init``, ``nova capture`` of a one-line program,
   ``nova verify`` of the capsule, and the run listed by ``/api/runs``;
8. ``docker compose restart``, then ``down`` and ``up`` again: each time the
   token, the sealed capsule and a row written to PostgreSQL are still there;
9. ``docker compose down -v`` (unless ``--keep``).

It refuses to start when a Compose project called ``novafabric`` or one of its
volumes already exists, because the bundle fixes that project name and the
last step deletes the volumes, and it refuses a ``--workdir`` that is not
empty. Every command runs without ``COMPOSE_*`` environment variables, so an
exported ``COMPOSE_PROJECT_NAME`` or ``COMPOSE_FILE`` cannot point it at
another deployment. Run it on a host that holds no NovaFabric deployment,
such as a CI runner.

Prints one ``PASS``/``WARN``/``FAIL`` line per check and exits 1 when any check
fails.
Secrets are never printed: logs shown after a failure have the token and the
password replaced.

Standard library only. Usage::

    python3 scripts/compose_bundle_smoke.py dist/novafabric-compose-0.110.0.tar.gz \\
        --workdir /tmp/smoke [--sudo-chown] [--keep]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

PROJECT = "novafabric"
VOLUMES = (f"{PROJECT}_pg-data", f"{PROJECT}_kuzu-data")
PORT = 4321
CONTAINER_UID = 1000
TOKEN_PATH = "/data/nova/.serve-token"
CAPSULE_DIR = "/data/capsules"
_RUN_ID_RE = re.compile(r"run_id=([0-9A-Z]{26})")
_MARKER_TABLE = "nova_bundle_smoke_marker"
#: The last release whose `nova serve` printed its token where stdout is not a
#: terminal (fixed after 0.110.0): a token in its logs is a WARN, not a FAIL.
_TOKEN_LOGGED_UNTIL = (0, 110, 0)
#: Log lines that mean a component did not start, though the healthcheck passed
#: (a hardened, read-only root filesystem once broke the TV-5 view this way).
_STARTUP_ERRORS = (
    "Read-only file system",
    "Permission denied",
    "No space left on device",
    "failed to mount",
    "Traceback (most recent call last)",
)


class SmokeError(Exception):
    """A check failed; the remaining checks depend on it."""


@dataclass
class Result:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], Path, int], Result]
Http = Callable[[str, "str | None"], "tuple[int, str]"]


def run_command(cmd: Sequence[str], cwd: Path, timeout: int) -> Result:
    # COMPOSE_PROJECT_NAME / COMPOSE_FILE would override the bundle's own `name:`
    # and compose.yaml, and send `down -v` to another deployment.
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    try:
        proc = subprocess.run(
            list(cmd), cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {timeout} s")
    except FileNotFoundError as exc:
        return Result(127, "", str(exc))
    return Result(proc.returncode, proc.stdout, proc.stderr)


def http_get(url: str, token: str | None) -> tuple[int, str]:
    request = urllib.request.Request(url)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - loopback
            return response.status, response.read(1 << 20).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


@dataclass
class Smoke:
    bundle: Path
    workdir: Path
    run: Runner = run_command
    http: Http = http_get
    sudo_chown: bool = False
    keep: bool = False
    wait_timeout: int = 300
    out: Callable[[str], None] = print
    failures: list[str] = field(default_factory=list)
    secrets_seen: list[str] = field(default_factory=list)
    top: Path | None = None
    version: str = ""

    # --- reporting -------------------------------------------------------------

    def ok(self, name: str, detail: str) -> None:
        self.out(f"PASS  {name:<16} {detail}")

    def warn(self, name: str, detail: str) -> None:
        self.out(f"WARN  {name:<16} {self.redact(detail)}")

    def fail(self, name: str, detail: str) -> None:
        self.failures.append(name)
        self.out(f"FAIL  {name:<16} {self.redact(detail)}")

    def fatal(self, name: str, detail: str) -> NoReturn:
        self.fail(name, detail)
        raise SmokeError(name)

    def redact(self, text: str) -> str:
        for value in self.secrets_seen:
            if value:
                text = text.replace(value, "<redacted>")
                # A wrapped banner splits a value once: redact both ends too.
                if len(value) >= 24:
                    text = text.replace(value[:12], "<redacted>")
                    text = text.replace(value[-12:], "<redacted>")
        return text

    # --- helpers ---------------------------------------------------------------

    @property
    def dir(self) -> Path:
        assert self.top is not None
        return self.top

    def compose(self, *args: str, timeout: int = 120) -> Result:
        return self.run(["docker", "compose", *args], self.dir, timeout)

    def must(self, name: str, *args: str, timeout: int = 120) -> Result:
        res = self.compose(*args, timeout=timeout)
        if res.returncode != 0:
            tail = (res.stderr or res.stdout).strip().splitlines()[-5:]
            self.fatal(name, f"docker compose {' '.join(args)} exited {res.returncode}: "
                       + " | ".join(tail))
        return res

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{PORT}{path}"

    # --- steps -----------------------------------------------------------------

    def refuse_existing_project(self) -> None:
        res = self.run(
            ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}",
             "--format", "{{.Names}}"],
            self.workdir, 60,
        )
        if res.returncode != 0:
            self.fatal("clean-host", f"docker ps exited {res.returncode}: {res.stderr.strip()}")
        vols = self.run(["docker", "volume", "ls", "--format", "{{.Name}}"], self.workdir, 60)
        if vols.returncode != 0:
            self.fatal("clean-host", f"docker volume ls exited {vols.returncode}")
        found = sorted(set(res.stdout.split()) | (set(vols.stdout.split()) & set(VOLUMES)))
        if found:
            self.fatal(
                "clean-host",
                f"a '{PROJECT}' deployment already exists here ({', '.join(found)}); "
                "this smoke deletes its volumes at the end, so it runs only on a clean host",
            )
        self.ok("clean-host", f"no '{PROJECT}' containers or volumes on this host")

    def unpack(self) -> None:
        top = ""
        if any(self.workdir.iterdir()):
            self.fatal("unpack", f"{self.workdir} is not empty")
        try:
            with tarfile.open(self.bundle, "r:gz") as tar:
                members = tar.getmembers()
                tops = {m.name.split("/", 1)[0] for m in members}
                if len(tops) != 1:
                    self.fatal("unpack", f"expected one top directory, found {sorted(tops)}")
                top = tops.pop()
                if not top.startswith("novafabric-compose-"):
                    self.fatal("unpack", f"unexpected top directory {top!r}")
                for m in members:
                    if not (m.isfile() or m.isdir()) or ".." in Path(m.name).parts:
                        self.fatal("unpack", f"refusing member {m.name!r}")
                tar.extractall(self.workdir, filter="data")
        except (OSError, tarfile.TarError) as exc:
            self.fatal("unpack", str(exc))
        self.top = self.workdir / top
        self.version = top.removeprefix("novafabric-compose-")
        self.ok("unpack", f"{self.bundle.name} -> {top}/")

    def sums(self) -> None:
        sums = self.dir / "SHA256SUMS"
        if not sums.is_file():
            self.fatal("sha256sums", "SHA256SUMS is missing")
        names = []
        for line in sums.read_text(encoding="utf-8").splitlines():
            digest, sep, name = line.partition("  ")
            if not sep or not re.fullmatch(r"[0-9a-f]{64}", digest) or "/" in name:
                self.fatal("sha256sums", f"malformed SHA256SUMS line {line[:80]!r}")
            path = self.dir / name
            if not path.is_file():
                self.fatal("sha256sums", f"{name}: listed but missing")
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                self.fatal("sha256sums", f"{name}: checksum does not match")
            names.append(name)
        files = {p.name for p in self.dir.iterdir() if p.is_file()} - {"SHA256SUMS"}
        if not names or set(names) != files:
            self.fatal("sha256sums", f"SHA256SUMS does not list exactly the bundle's files "
                       f"(unlisted: {sorted(files - set(names))})")
        meta = json.loads((self.dir / "bundle.json").read_text(encoding="utf-8"))
        if meta.get("version") != self.version:
            self.fatal("sha256sums", f"bundle.json version {meta.get('version')!r} "
                       f"is not the directory's {self.version!r}")
        self.ok("sha256sums", f"{len(names)} files OK, version {self.version}")

    def env(self) -> Path:
        data = self.workdir / "data"
        password = secrets.token_hex(32)
        self.secrets_seen.append(password)
        fd = os.open(self.dir / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"NOVA_POSTGRES_PASSWORD={password}\nNOVA_DATA_DIR={data}\n")
        for sub in ("capsules", "nova"):
            (data / sub).mkdir(parents=True, exist_ok=True)
        if self.sudo_chown and os.getuid() != CONTAINER_UID:
            res = self.run(["sudo", "chown", "-R", f"{CONTAINER_UID}:{CONTAINER_UID}", str(data)],
                           self.workdir, 60)
            if res.returncode != 0:
                self.fatal("env", f"sudo chown exited {res.returncode}: {res.stderr.strip()}")
        self.ok("env", f".env written (mode 0600), data in {data}")
        return data

    def preflight(self) -> None:
        res = self.run([sys.executable, "-I", "compose_preflight.py", "--compose-file",
                        "compose.yaml"], self.dir, 120)
        if res.returncode != 0:
            bad = [ln for ln in res.stdout.splitlines() if ln.startswith("FAIL")]
            self.fatal("preflight", f"exited {res.returncode}: " + " | ".join(bad[:5]))
        summary = next((ln.strip() for ln in res.stdout.splitlines() if " pass," in ln), "")
        self.ok("preflight", summary or "exit 0")
        self.must("compose-config", "config", "--quiet")
        self.ok("compose-config", "docker compose config --quiet")

    def start(self, name: str) -> None:
        self.must(name, "up", "-d", "--wait", "--wait-timeout", str(self.wait_timeout),
                  timeout=self.wait_timeout + 60)
        self.ok(name, "services healthy")

    def port(self) -> None:
        res = self.must("port", "ps", "--format", "json")
        text = res.stdout.strip()
        try:
            parsed = json.loads(text) if text.startswith("[") else [
                json.loads(line) for line in text.splitlines() if line.strip()
            ]
        except ValueError:
            self.fatal("port", "docker compose ps --format json printed no JSON")
        published = sorted(
            {
                (str(c.get("Service")), str(p.get("URL")), int(p.get("PublishedPort") or 0))
                for c in parsed
                for p in (c.get("Publishers") or [])
                if p.get("PublishedPort")
            }
        )
        want = [("nova", "127.0.0.1", PORT)]
        if published != want:
            shown = ", ".join(f"{s} {u}:{n}" for s, u, n in published) or "nothing"
            self.fatal("port", f"published: {shown}; expected only nova on 127.0.0.1:{PORT}")
        self.ok("port", f"only nova is published, on 127.0.0.1:{PORT}")

    def token(self) -> str:
        res = self.must("token", "exec", "-T", "nova", "cat", TOKEN_PATH)
        token = res.stdout.strip()
        if len(token) < 32:
            self.fatal("token", f"{TOKEN_PATH} holds no usable token")
        if token not in self.secrets_seen:
            self.secrets_seen.append(token)
        return token

    def health_and_auth(self, name: str, token: str) -> None:
        for path in ("/livez", "/readyz"):
            status, _ = self.http(self.url(path), None)
            if status != 200:
                self.fatal(name, f"GET {path} answered {status}")
        status, _ = self.http(self.url("/api/runs"), None)
        if status != 401:
            self.fatal(name, f"GET /api/runs without a token answered {status}, not 401")
        status, _ = self.http(self.url("/api/runs"), "x" + token)
        if status != 401:
            self.fatal(name, f"GET /api/runs with a wrong token answered {status}, not 401")
        status, _ = self.http(self.url("/api/runs"), token)
        if status != 200:
            self.fatal(name, f"GET /api/runs with the token answered {status}")
        self.ok(name, "/livez /readyz 200; /api/runs 401 with no or a wrong token, 200 with it")

    def token_logged_by_design(self) -> bool:
        try:
            parts = tuple(int(x) for x in self.version.split(".")[:3])
        except ValueError:
            return False
        return parts <= _TOKEN_LOGGED_UNTIL

    def logs_hold_no_secret(self, name: str = "logs") -> None:
        res = self.compose("logs", "--no-color", "nova", "postgres", timeout=60)
        text = res.stdout + res.stderr
        # The dashboard prints its banner in a fixed-width panel, which can wrap a
        # long value once: one end of a 43-character token always survives.
        leaked = [
            label
            for label, value in zip(("password", "token"), self.secrets_seen[:2], strict=False)
            if value and (value[:12] in text or value[-12:] in text)
        ]
        if res.returncode != 0:
            self.fail(name, f"docker compose logs exited {res.returncode}")
        elif leaked == ["token"] and self.token_logged_by_design():
            self.warn(name, f"docker compose logs contain the token: {self.version} prints the "
                      "dashboard URL with it; releases after 0.110.0 print a fingerprint")
        elif leaked:
            self.fail(name, f"docker compose logs contain the {' and the '.join(leaked)}")
        else:
            self.ok(name, "neither the token nor the password appears in the logs")

    def logs_hold_no_startup_error(self, name: str) -> None:
        res = self.compose("logs", "--no-color", "nova", "postgres", timeout=60)
        found = [
            line.strip() for line in (res.stdout + res.stderr).splitlines()
            if any(marker in line for marker in _STARTUP_ERRORS)
        ]
        if res.returncode != 0:
            self.fail(name, f"docker compose logs exited {res.returncode}")
        elif found:
            self.fail(name, f"{len(found)} startup error line(s), first: {found[0][:160]}")
        else:
            self.ok(name, "no startup error in the logs")

    def evidence(self) -> str:
        self.must("seal-init", "exec", "-T", "nova", "nova", "seal", "init")
        res = self.must("capture", "exec", "-T", "nova", "nova", "capture", "-o", CAPSULE_DIR,
                        "--", "python", "-c", "print(42)", timeout=300)
        match = _RUN_ID_RE.search(res.stdout + res.stderr)
        if match is None:
            self.fatal("capture", "nova capture printed no run_id")
        run_id = match.group(1)
        self.ok("capture", f"capsule {run_id} written to {CAPSULE_DIR}")
        return run_id

    def verify(self, name: str, run_id: str, token: str) -> None:
        res = self.compose("exec", "-T", "nova", "nova", "verify", f"{CAPSULE_DIR}/{run_id}",
                           timeout=120)
        if res.returncode != 0 or "signature_ok=True" not in res.stdout.replace("\n", " "):
            self.fatal(name, f"nova verify exited {res.returncode} without signature_ok=True")
        status, body = self.http(self.url("/api/runs"), token)
        try:
            listed = {r.get("run_id") for r in json.loads(body).get("runs", [])}
        except (ValueError, AttributeError):
            listed = set()
        if status != 200 or run_id not in listed:
            self.fatal(name, f"run {run_id} is not listed by GET /api/runs ({status})")
        self.ok(name, f"capsule {run_id} verifies (signature_ok=True) and is listed")

    def psql(self, name: str, sql: str) -> str:
        res = self.must(name, "exec", "-T", "postgres", "psql", "-U", "nova", "-d", "nova",
                        "-v", "ON_ERROR_STOP=1", "-tAc", sql)
        return res.stdout.strip()

    def after_restart(self, name: str, token: str, run_id: str, marker: str) -> None:
        if self.token() != token:
            self.fatal(name, f"the token in {TOKEN_PATH} changed")
        self.health_and_auth(f"{name}-auth", token)
        self.logs_hold_no_secret(f"{name}-logs")
        self.logs_hold_no_startup_error(f"{name}-startup")
        self.verify(f"{name}-capsule", run_id, token)
        got = self.psql(f"{name}-db", f"SELECT v FROM {_MARKER_TABLE}")
        if got != marker:
            self.fatal(f"{name}-db", "the row written to PostgreSQL before is gone")
        self.ok(name, "token, capsule and PostgreSQL row survived")

    def teardown(self) -> None:
        if self.top is None or self.keep:
            return
        res = self.compose("down", "-v", "--remove-orphans", timeout=180)
        if res.returncode != 0:
            self.fail("teardown", f"docker compose down -v exited {res.returncode}")
        else:
            self.ok("teardown", "stack and volumes removed")

    def diagnostics(self) -> None:
        if self.top is None:
            return
        for args in (("ps", "-a"), ("logs", "--no-color", "--tail", "60")):
            res = self.compose(*args, timeout=60)
            self.out(f"--- docker compose {' '.join(args)} ---")
            self.out(self.redact(res.stdout + res.stderr).rstrip())

    def main(self) -> int:
        try:
            self.workdir.mkdir(parents=True, exist_ok=True)
            self.refuse_existing_project()
            self.unpack()
            self.sums()
            self.env()
            self.preflight()
            self.must("pull", "pull", "--quiet", timeout=900)
            self.ok("pull", "pinned images pulled")
            self.start("up")
            self.port()
            token = self.token()
            self.health_and_auth("auth", token)
            self.logs_hold_no_secret()
            self.logs_hold_no_startup_error("startup")
            run_id = self.evidence()
            self.verify("verify", run_id, token)
            marker = secrets.token_hex(8)
            self.psql("db-write", f"CREATE TABLE {_MARKER_TABLE} (v text); "
                      f"INSERT INTO {_MARKER_TABLE} VALUES ('{marker}')")
            self.must("restart", "restart", timeout=300)
            self.start("restart-up")
            self.after_restart("restart", token, run_id, marker)
            self.must("down", "down", timeout=180)
            self.ok("down", "stack stopped, volumes kept")
            self.start("up-again")
            self.after_restart("up-again", token, run_id, marker)
        except SmokeError:
            self.diagnostics()
        finally:
            self.teardown()
        if self.failures:
            self.out(f"\n{len(self.failures)} check(s) failed: {', '.join(self.failures)}")
            return 1
        self.out(f"\nCompose bundle {self.version}: every check passed")
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deploy a Compose release bundle on this host and check it end to end."
    )
    parser.add_argument("bundle", type=Path, help="novafabric-compose-<version>.tar.gz")
    parser.add_argument("--workdir", type=Path, required=True,
                        help="empty directory to unpack into; the data directory goes here too")
    parser.add_argument("--sudo-chown", action="store_true",
                        help=f"chown the data directory to uid {CONTAINER_UID} with sudo, "
                        "as the bundle README tells an operator who is not that uid")
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--wait-timeout", type=int, default=300, metavar="SECONDS")
    args = parser.parse_args(argv)
    smoke = Smoke(bundle=args.bundle, workdir=args.workdir, sudo_chown=args.sudo_chown,
                  keep=args.keep, wait_timeout=args.wait_timeout)
    return smoke.main()


if __name__ == "__main__":
    sys.exit(main())
