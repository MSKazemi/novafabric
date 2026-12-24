#!/usr/bin/env python3
"""Run the role's nginx site in a real nginx, in front of a real `nova server`.

Status: EXPERIMENTAL, started by hand. It renders templates/nginx.conf.j2 with the role's
own defaults and test values, makes a throwaway self-signed certificate, starts one
`nova server start` (SQLite, local files) on loopback and one nginx container on the host
network, and checks over HTTPS what the README says about the proxy.

It does not run the playbook: package installation, handlers and the distribution's own
nginx.conf are not covered (ci/idempotence.sh applies the play, with the proxy off).

Usage, from the repository root (needs docker, openssl and the `server` extra; Linux):

    uv run python deploy/ansible/ci/proxy_check.py [--listen ADDRESS] [--keep-logs DIR]

The proxy listens on the Docker bridge address by default: an address of this host that is
not loopback, so "the backend is not reachable from outside" is a real check, and one the
local network does not route to. The upload checks need about 1.5 GB of free disk for a
short time.

Everything it starts is its own: one server process, one container with a unique name, and
one temporary directory. All three are removed at the end, also after a failure.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import io
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import jinja2
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles" / "novafabric"
#: BSD-2-Clause. Override with NGINX_IMAGE to try another nginx version.
NGINX_IMAGE = (
    "nginx:1.30-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"
)
SERVER_NAME = "nova.example.test"
CONF_DIR = "/etc/nginx/conf.d"
UPLOAD_LIMIT = 268_435_456  # server.ingest.max_upload_bytes, the documented default
SPOOFED = "203.0.113.9"  # TEST-NET-3: never a real client
BOUNDARY = "novafabricproxycheck"
#: Client addresses. All of 127.0.0.0/8 is this host, so each one is a distinct client.
CLIENT, NOISY, QUIET = "127.0.0.1", "127.0.0.2", "127.0.0.3"


class CheckFailed(AssertionError):
    """The proxy did not do what the role's documentation says."""


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


# --------------------------------------------------------------------- the role's files


def render_site(**overrides: Any) -> str:
    """The nginx site as the role writes it: its defaults, then ``overrides``."""
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    env.filters["bool"] = lambda v: str(v).strip().lower() in ("1", "true", "yes", "on")
    settings = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    settings.update(ansible_managed="Ansible managed", **overrides)
    template = (ROLE / "templates" / "nginx.conf.j2").read_text(encoding="utf-8")
    return env.from_string(template).render(**settings)


def server_config(port: int) -> dict[str, Any]:
    """What the role puts in server.yaml, with an `admin` budget small enough to exhaust."""
    return {
        "backend": "sqlite",
        "host": "127.0.0.1",
        "port": port,
        "rate_limits": {"enabled": True, "admin": {"rate": 0.01, "burst": 3}},
    }


def capsule_body(run_id: str, size: int, path: Path) -> None:
    """Write a multipart upload of one capsule, exactly ``size`` bytes, to ``path``."""
    head = (
        f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="capsule"; '
        'filename="capsule.zip"\r\nContent-Type: application/zip\r\n\r\n'
    ).encode()
    tail = f"\r\n--{BOUNDARY}--\r\n".encode()
    manifest = yaml.safe_dump(
        {
            "schema_version": "0.1",
            "run_id": run_id,
            "created_at": "2026-01-01T00:00:00Z",
            "command": ["true"],
            "status": "success",
        }
    )

    def archive(target: Any, padding: int) -> None:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as z:
            z.writestr("capsule.yaml", manifest)
            with z.open(zipfile.ZipInfo("padding.bin"), "w") as member:
                block = bytes(1 << 20)
                while padding > 0:
                    padding -= member.write(block[: min(padding, len(block))])

    empty = io.BytesIO()
    archive(empty, 0)
    with path.open("wb") as f:
        f.write(head)
        zipped = path.with_suffix(".zip")
        archive(zipped, size - len(head) - len(tail) - len(empty.getvalue()))
        with zipped.open("rb") as z:
            shutil.copyfileobj(z, f, 1 << 20)
        zipped.unlink()
        f.write(tail)
    expect(path.stat().st_size == size, f"test body is {path.stat().st_size}, not {size}")


# --------------------------------------------------------------------- processes


def free_port(address: str) -> int:
    with socket.socket() as s:
        s.bind((address, 0))
        return int(s.getsockname()[1])


def run(*argv: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False, **kwargs)


def bridge_address() -> str:
    found = run(
        "docker", "network", "inspect", "bridge",
        "--format", "{{(index .IPAM.Config 0).Gateway}}",
    )
    expect(found.returncode == 0 and bool(found.stdout.strip()), f"docker: {found.stderr}")
    return found.stdout.strip()


def make_certificate(directory: Path) -> None:
    made = run(
        "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
        "-nodes", "-days", "2", "-subj", f"/CN={SERVER_NAME}",
        "-addext", f"subjectAltName=DNS:{SERVER_NAME}",
        "-keyout", str(directory / "privkey.pem"), "-out", str(directory / "fullchain.pem"),
    )  # fmt: skip
    expect(made.returncode == 0, f"openssl: {made.stderr}")
    (directory / "privkey.pem").chmod(0o600)


@contextlib.contextmanager
def nova_server(work: Path, port: int, token: str) -> Iterator[Path]:
    """`nova server start` with a private home; yields its log file."""
    home = work / "home"
    home.mkdir()
    config = work / "server.yaml"
    config.write_text(yaml.safe_dump(server_config(port)), encoding="utf-8")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "TMPDIR": str(work),
        "NOVAFABRIC_HOME": str(home / "nova"),
        "NOVAFABRIC_SERVER_TOKEN": token,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[name] = str(home / name.lower())
    if "PYTHONPATH" in os.environ:
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    log = work / "server.log"
    argv = [
        sys.executable, "-c", "from novafabric.cli.main import app; app()",
        "server", "start", "--config", str(config), "--workers", "1", "--log-format", "json",
    ]  # fmt: skip
    with log.open("wb") as out:
        process = subprocess.Popen(argv, env=env, cwd=home, stdout=out, stderr=out)
    try:
        for _ in range(240):
            if process.poll() is not None:
                break
            with contextlib.suppress(OSError, http.client.HTTPException):
                probe = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                probe.request("GET", "/readyz")
                if probe.getresponse().status == 200:
                    break
            time.sleep(0.5)
        else:
            raise CheckFailed("nova server was not ready after 120 s")
        expect(process.poll() is None, f"nova server stopped:\n{log.read_text()[-3000:]}")
        yield log
    finally:
        process.terminate()
        try:
            process.wait(30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextlib.contextmanager
def nginx(work: Path, image: str) -> Iterator[str]:
    """The site in a container of its own; yields the container's name."""
    name = f"nova-proxy-check-{os.getpid()}-{secrets.token_hex(3)}"
    # The whole directory: the image's default site would take port 80 of this host.
    mounts = ["-v", f"{work / 'conf.d'}:{CONF_DIR}:ro", "-v", f"{work / 'tls'}:/tls:ro"]
    tested = run("docker", "run", "--rm", "--name", name, "--network", "host", *mounts,
                 image, "nginx", "-t")  # fmt: skip
    expect(tested.returncode == 0, f"nginx -t refused the site:\n{tested.stderr}")
    expect("[warn]" not in tested.stderr, f"nginx -t warned:\n{tested.stderr}")
    started = run("docker", "run", "-d", "--name", name, "--network", "host", *mounts, image)
    try:
        expect(started.returncode == 0, f"docker run: {started.stderr}")
        yield name
    finally:
        run("docker", "rm", "-f", name)


# --------------------------------------------------------------------- the client


class Proxy:
    """HTTPS requests to the proxy, checking its certificate and name."""

    def __init__(self, address: str, port: int, token: str, ca: Path) -> None:
        self.address, self.port, self.token = address, port, token
        self.tls = ssl.create_default_context(cafile=str(ca))

    def connect(self, client: str = CLIENT, timeout: float = 280) -> http.client.HTTPConnection:
        raw = socket.create_connection(
            (self.address, self.port), timeout=timeout, source_address=(client, 0)
        )
        connection = http.client.HTTPConnection(SERVER_NAME, self.port, timeout=timeout)
        connection.sock = self.tls.wrap_socket(raw, server_hostname=SERVER_NAME)
        return connection

    def send(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: Any = None,
        client: str = CLIENT,
        authorized: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        sent = dict(headers or {})
        if authorized:
            sent["Authorization"] = f"Bearer {self.token}"
        connection = self.connect(client)
        try:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                # A refused upload may be answered before the whole body is sent.
                connection.request(method, path, body=body, headers=sent)
            response = connection.getresponse()
            return (
                response.status,
                {k.lower(): v for k, v in response.getheaders()},
                response.read(),
            )
        finally:
            connection.close()

    def upload(self, body: Path) -> tuple[int, dict[str, str], bytes]:
        with body.open("rb") as f:
            return self.send(
                "POST",
                "/v0/capsules",
                body=f,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
                    "Content-Length": str(body.stat().st_size),
                },
            )


class Checks:
    """One method per claim, run in order. Each returns what it saw, for the report."""

    def __init__(self, proxy: Proxy, backend_port: int, work: Path, container: str) -> None:
        self.proxy, self.backend_port, self.work, self.container = (
            proxy, backend_port, work, container,
        )  # fmt: skip
        self.run_id = "01PRXYCHECK0000000000000001"
        # Started first and read last: it takes the server's 30 s, whatever else runs.
        self.silent: Future[tuple[int, float]] = ThreadPoolExecutor(1).submit(self._hold_stream)

    def nginx_logs(self) -> tuple[str, str]:
        """The access log and the error log (the image sends them to stdout and stderr)."""
        logs = run("docker", "logs", self.container)
        return logs.stdout, logs.stderr

    def health(self) -> str:
        for path in ("/readyz", "/health"):
            status, _, _ = self.proxy.send("GET", path, authorized=False)
            expect(status == 200, f"{path} answered {status}")
        status, _, _ = self.proxy.send("GET", "/v0/version", authorized=False)
        expect(status == 401, f"a request without a token answered {status}")
        status, _, _ = self.proxy.send("GET", "/v0/version")
        expect(status == 200, f"a request with the token answered {status}")
        return "/readyz and /health 200; /v0 needs the token"

    def upload_at_the_limit(self) -> str:
        body = self.work / "at-limit.bin"
        capsule_body(self.run_id, UPLOAD_LIMIT, body)
        try:
            status, _, answer = self.proxy.upload(body)
        finally:
            body.unlink()
        expect(status == 201, f"{UPLOAD_LIMIT} bytes answered {status}: {answer[:300]!r}")
        return f"{UPLOAD_LIMIT} bytes answered 201"

    def upload_above_the_limit(self) -> str:
        body = self.work / "above-limit.bin"
        capsule_body("01PRXYCHECK0000000000000002", UPLOAD_LIMIT + 1, body)
        try:
            status, headers, answer = self.proxy.upload(body)
        finally:
            body.unlink()
        expect(status == 413, f"{UPLOAD_LIMIT + 1} bytes answered {status}: {answer[:300]!r}")
        expect(
            headers.get("content-type", "").startswith("application/json"),
            f"the 413 is nginx's page, not the server's error: {answer[:200]!r}",
        )
        code = json.loads(answer)["error"]["code"]
        expect(code == "payload_too_large", f"error code {code!r}")
        return f"{UPLOAD_LIMIT + 1} bytes answered 413 payload_too_large"

    def upload_far_above_the_limit(self) -> str:
        # Declared only: nginx refuses on the length, before it takes the body.
        connection = self.proxy.connect()
        connection.putrequest("POST", "/v0/capsules")
        connection.putheader("Authorization", f"Bearer {self.proxy.token}")
        connection.putheader("Content-Type", f"multipart/form-data; boundary={BOUNDARY}")
        connection.putheader("Content-Length", str(UPLOAD_LIMIT * 2))
        connection.endheaders()
        response = connection.getresponse()
        served_by = response.getheader("Content-Type", "")
        connection.close()
        expect(response.status == 413, f"answered {response.status}")
        expect(served_by.startswith("text/html"), f"not nginx's own answer: {served_by}")
        return f"{UPLOAD_LIMIT * 2} bytes refused by nginx itself (413)"

    def event_stream(self) -> str:
        """The first event of a replay must arrive before the last one is sent.

        The server looks for events every 0.1 s, so a stream that nothing held back
        spreads over more than one read. A fast replay can fit in one: try again then.
        """
        for _ in range(10):
            count, gap = self._replay_events()
            if gap > 0.05:
                return f"{count} events, {gap:.2f} s from the first to the last"
        raise CheckFailed("every event of 10 replays arrived at once")

    def _replay_events(self) -> tuple[int, float]:
        status, _, answer = self.proxy.send(
            "POST",
            "/v0/replays",
            body=json.dumps({"run_id": self.run_id, "mode": "forensic"}),
            headers={"Content-Type": "application/json"},
        )
        expect(status == 202, f"POST /v0/replays answered {status}: {answer[:300]!r}")
        replay = json.loads(answer)["replay_id"]
        connection = self.proxy.connect()
        connection.request(
            "GET",
            f"/v0/replays/{replay}/events",
            headers={"Authorization": f"Bearer {self.proxy.token}"},
        )
        response = connection.getresponse()
        expect(response.status == 200, f"events answered {response.status}")
        kind = response.getheader("Content-Type", "")
        expect(kind.startswith("text/event-stream"), f"content type {kind}")
        started, arrivals, last = time.monotonic(), [], b""
        while line := response.readline():
            if line.startswith(b"data:"):
                arrivals.append(time.monotonic() - started)
                last = line
        connection.close()
        expect(b'"replay_id"' in last, f"no final event: {last[:200]!r}")
        return len(arrivals), arrivals[-1] - arrivals[0]

    def _hold_stream(self) -> tuple[int, float]:
        from novafabric.jobs.store import JobStore

        store = JobStore(self.work / "home" / "nova" / "jobs.db")
        job = store.enqueue("replay", {"run_id": self.run_id, "mode": "forensic"}, max_attempts=1)
        job_id = job if isinstance(job, str) else job.job_id
        claimed = store.claim_job(job_id, "proxy-check", lease_seconds=600)
        expect(claimed is not None, "could not claim the test job")
        started = time.monotonic()
        status, _, _ = self.proxy.send("GET", f"/v0/replays/{job_id}/events")
        return status, time.monotonic() - started

    def long_silent_stream(self) -> str:
        """A stream that sends nothing until its job ends is not cut by the proxy."""
        status, took = self.silent.result(120)
        expect(status == 200, f"answered {status}")
        expect(took > 25, f"ended after {took:.1f} s; the server holds it for about 30 s")
        return f"held open for {took:.0f} s without a byte, then ended by the server"

    def no_websocket(self) -> str:
        status, _, _ = self.proxy.send(
            "GET",
            "/v0/version",
            headers={
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": "AAAAAAAAAAAAAAAAAAAAAA==",
            },
        )
        expect(status == 200, f"answered {status}")
        return "the server has no WebSocket route; an upgrade request is served as plain HTTP"

    def redirects_keep_the_public_name(self) -> str:
        """The server builds Location from the scheme and host the proxy sends."""
        for spoof in (
            {},
            {
                "Host": "evil.example",
                "X-Forwarded-Host": "evil.example",
                "X-Forwarded-Proto": "http",
                "X-Forwarded-Port": "80",
                "Forwarded": "for=203.0.113.9;host=evil.example;proto=http",
            },
        ):
            status, headers, _ = self.proxy.send("GET", "/v0/capsules/", headers=spoof)
            location = headers.get("location", "")
            expect(status == 307, f"/v0/capsules/ answered {status}")
            wanted = f"https://{SERVER_NAME}:{self.proxy.port}/v0/capsules"
            expect(location == wanted, f"Location is {location!r}, not {wanted!r}")
        return "Location keeps https and the server name, whatever the client claims"

    def rate_limit_follows_the_real_client(self) -> str:
        """Unauthenticated requests share a budget per client address (3 here)."""

        def ask(client: str, claimed: str) -> int:
            status, _, _ = self.proxy.send(
                "GET",
                "/v0/admin/roles",
                client=client,
                authorized=False,
                headers={
                    "X-Forwarded-For": claimed,
                    "X-Real-IP": claimed,
                    "Forwarded": f"for={claimed}",
                },
            )
            return status

        seen = [ask(NOISY, f"203.0.113.{n}") for n in range(1, 7)]
        expect(429 not in seen[:3], f"limited too early: {seen}")
        expect(seen[3:] == [429] * 3, f"a claimed address bought a fresh budget: {seen}")
        # A client that claims the noisy one's address must not be charged for it.
        other = ask(QUIET, NOISY)
        expect(other != 429, "another client was limited too")
        return f"one client: {seen}; another client: {other}"

    def server_sees_the_real_client(self) -> str:
        log = (self.work / "server.log").read_text(encoding="utf-8", errors="replace")
        expect(NOISY in log and QUIET in log, "client addresses missing from the server log")
        expect("203.0.113." not in log, "a claimed address reached the server log")
        return "the server log has the connecting addresses only"

    def audit_actor_is_the_token(self) -> str:
        claimed = "mallory-claimed"
        status, _, answer = self.proxy.send(
            "DELETE",
            f"/v0/capsules/{self.run_id}",
            headers={
                "X-Forwarded-User": claimed,
                "X-Remote-User": claimed,
                "X-Forwarded-For": SPOOFED,
            },
        )
        expect(status == 200, f"delete answered {status}: {answer[:300]!r}")
        logs = list((self.work / "home").rglob("*audit*.jsonl"))
        audit = "".join(p.read_text(encoding="utf-8") for p in logs)
        expect(self.run_id in audit, "the delete is not in the audit log")
        expect(claimed not in audit and SPOOFED not in audit, "a client header is in the audit log")
        expect('"local-admin"' in audit, "the token's identity is not the recorded actor")
        return "local-admin, the token's identity; nothing from the client's headers"

    def plain_http_is_refused(self) -> str:
        connection = http.client.HTTPConnection(self.proxy.address, self.proxy.port, timeout=30)
        connection.request("GET", "/readyz")
        response = connection.getresponse()
        body = response.read()
        connection.close()
        expect(response.status == 400, f"answered {response.status}")
        expect(b"plain HTTP request was sent to HTTPS port" in body, f"{body[:200]!r}")
        return "400 from nginx, nothing forwarded"

    def old_tls_is_refused(self) -> str:
        offered = []
        for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
            context = ssl.create_default_context(cafile=str(self.work / "tls" / "fullchain.pem"))
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.maximum_version = version
            with (
                socket.create_connection((self.proxy.address, self.proxy.port), 30) as raw,
                context.wrap_socket(raw, server_hostname=SERVER_NAME) as tls,
            ):
                offered.append(tls.version())
        expect(offered == ["TLSv1.2", "TLSv1.3"], f"the proxy answered with {offered}")
        old = run(
            "openssl", "s_client", "-connect", f"{self.proxy.address}:{self.proxy.port}",
            "-tls1_1", "-cipher", "ALL:@SECLEVEL=0", input="",
        )  # fmt: skip
        refused = "alert protocol version" in old.stderr
        expect(refused, f"TLS 1.1 was not refused with a protocol alert: {old.stderr[-300:]}")
        return f"{' and '.join(map(str, offered))} work; TLS 1.1 is refused"

    def backend_is_loopback_only(self) -> str:
        # The control: the same address does answer on the proxy's port.
        socket.create_connection((self.proxy.address, self.proxy.port), 10).close()
        try:
            socket.create_connection((self.proxy.address, self.backend_port), 10).close()
        except ConnectionRefusedError:
            return f"{self.proxy.address}:{self.backend_port} refused; the proxy port answers"
        raise CheckFailed("the backend port answers on a non-loopback address")

    def no_token_in_the_access_log(self) -> str:
        """Neither the Authorization header, a query string, nor a Referer is logged."""
        query, referer = f"q{secrets.token_hex(12)}", f"r{secrets.token_hex(12)}"
        status, _, _ = self.proxy.send(
            "GET",
            f"/v0/version?token={query}&access_token={query}",
            headers={"Referer": f"https://{SERVER_NAME}/?token={referer}"},
        )
        expect(status == 200, f"answered {status}")
        time.sleep(1)
        access, _ = self.nginx_logs()
        expect("/v0/version" in access, "the request is not in the access log")
        for what, value in (
            ("the bearer token", self.proxy.token),
            ("a token in the query string", query),
            ("a token in the Referer", referer),
        ):
            expect(value not in access, f"{what} is in the access log")
        log = (self.work / "server.log").read_text(encoding="utf-8", errors="replace")
        expect(self.proxy.token not in log and query not in log, "a token is in the server log")
        return f"{len(access.splitlines())} lines, none with a token"

    def all(self) -> list[Callable[[], str]]:
        return [
            self.health,
            self.old_tls_is_refused,
            self.plain_http_is_refused,
            self.backend_is_loopback_only,
            self.redirects_keep_the_public_name,
            self.rate_limit_follows_the_real_client,
            self.server_sees_the_real_client,
            self.no_websocket,
            self.no_token_in_the_access_log,
            self.upload_at_the_limit,
            self.upload_above_the_limit,
            self.upload_far_above_the_limit,
            self.event_stream,
            self.long_silent_stream,
            self.audit_actor_is_the_token,
        ]


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--listen", help="address of this host the proxy listens on")
    parser.add_argument("--keep-logs", type=Path, help="copy the logs to this directory")
    args = parser.parse_args()
    image = os.environ.get("NGINX_IMAGE", NGINX_IMAGE)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="nova-proxy-check-") as directory:
        work = Path(directory)
        for name in ("conf.d", "tls"):
            (work / name).mkdir()
        make_certificate(work / "tls")
        address = args.listen or bridge_address()
        port, backend_port = free_port(address), free_port("127.0.0.1")
        token = secrets.token_hex(24)
        site = render_site(
            novafabric_proxy_server_name=SERVER_NAME,
            novafabric_proxy_listen_address=address,
            novafabric_proxy_port=port,
            novafabric_proxy_tls_cert_path="/tls/fullchain.pem",
            novafabric_proxy_tls_key_path="/tls/privkey.pem",
            novafabric_port=backend_port,
        )
        (work / "conf.d" / "novafabric-ansible.conf").write_text(site, encoding="utf-8")
        with nova_server(work, backend_port, token), nginx(work, image) as container:
            proxy = Proxy(address, port, token, work / "tls" / "fullchain.pem")
            for _ in range(60):
                with contextlib.suppress(OSError):
                    socket.create_connection((address, port), 2).close()
                    break
                time.sleep(0.5)
            checks = Checks(proxy, backend_port, work, container)
            print(f"ok    nginx -t: accepted without a warning ({image.partition('@')[0]})")
            for check in checks.all():
                label = check.__name__.replace("_", " ")
                try:
                    print(f"ok    {label}: {check()}", flush=True)
                except Exception as exc:  # every check reports; one failure hides no other
                    failed += 1
                    print(f"FAIL  {label}: {type(exc).__name__}: {exc}", flush=True)
            if args.keep_logs:
                args.keep_logs.mkdir(parents=True, exist_ok=True)
                access, errors = checks.nginx_logs()
                (args.keep_logs / "nginx-access.log").write_text(access, encoding="utf-8")
                (args.keep_logs / "nginx-error.log").write_text(errors, encoding="utf-8")
                shutil.copy(work / "server.log", args.keep_logs / "server.log")
    print("all checks passed" if not failed else f"{failed} check(s) failed")
    return 1 if failed else 0


if __name__ == "__main__":
    # A failure before the first check (docker, nginx -t, the server) names itself.
    try:
        sys.exit(main())
    except CheckFailed as problem:
        sys.exit(re.sub(r"\n+$", "", f"FAIL  {problem}"))
