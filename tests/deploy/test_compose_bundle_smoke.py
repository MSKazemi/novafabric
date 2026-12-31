"""Tests for scripts/compose_bundle_smoke.py against a simulated Docker host.

The live run (a real ``docker compose`` deployment of a published bundle) happens
in ``verify-release.yml``'s ``compose-smoke`` job before a bundle is signed. These tests
pin the decisions the script makes: what it refuses to touch, what counts as a
failure, that it keeps going after a non-fatal failure, and that it never prints
a secret.
"""

from __future__ import annotations

import importlib.util
import io
import json
import stat
import sys
import tarfile
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


cbb = _load("build_compose_bundle")
smoke = _load("compose_bundle_smoke")

VERSION = "0.111.0"  # after the last release that printed its token (0.110.0)
DIGESTS = {"ghcr.io/mskazemi/novafabric": "sha256:" + "a" * 64, "postgres": "sha256:" + "b" * 64}
TOKEN = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ"  # 43, no repeated 12-character run
RUN_ID = "01M94C37DK8QC2TFCZVHNBHMEW"
#: Run ids of later captures (after an upgrade, after a roll-back).
LATER_RUN_IDS = ["01M94C37DK8QC2TFCZVHNBHMF0", "01M94C37DK8QC2TFCZVHNBHMF1"]


@pytest.fixture(autouse=True)
def _no_source_date_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)


def _build(tmp_path: Path, version: str = VERSION) -> Path:
    built = cbb.build(version, DIGESTS)
    path = tmp_path / built.file_name
    path.write_bytes(built.data)
    return path


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    return _build(tmp_path)


class FakeHost:
    """A Docker host the smoke deploys to: records every command and answers it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.cwds: list[str] = []  # the directory each call ran in (its name)
        self.dump = "PGDMP\x01\x0e\x00 custom-format archive"
        self.restored = False
        self.restore_rc = 0
        self.removed_volumes: list[str] = []
        self.backed_up_marker: str | None = None
        self.roles_created = False
        self.tcp_ready = False  # set by the README's pg_isready wait after a fresh start
        self.containers: list[str] = []
        self.volumes: list[str] = ["unrelated_data"]
        self.preflight_rc = 0
        self.publishers: list[tuple[str, str, int]] = [
            ("nova", "127.0.0.1", 4321), ("postgres", "", 0)  # an exposed, unpublished port
        ]
        self.ndjson = True
        self.logs_after_restart: str | None = None
        self.tokens = [TOKEN]  # token returned by each successive read
        self.logs = "nova-1  | fingerprint 3f2a, not shown because stdout is not a terminal\n"
        self.capture_out = "Capsule written: /data/capsules/{run_id}\n(run_id={run_id})\n"
        self.run_ids = [RUN_ID, *LATER_RUN_IDS]
        self.captured_ids: list[str] = []
        self.verify_out = "signature_ok=True, timestamp_ok=None, log_integrity_ok=True\n"
        self.marker: str | None = None
        self.later_table = False  # the table the smoke creates after the backup
        self.lose_marker_on_down = False
        self.fail_on: tuple[str, ...] | None = None
        self.unauth_status = 401
        self.running = False
        self.captured = False
        self.lists_runs = True
        # nova serve adds a later capture to its runs index in a background pass: the
        # number of list reads that still answer without it, and what that list says.
        self.index_lag = 0
        self.stale_reads = 0
        self.list_status = 200
        self.clock = 0.0  # seconds the smoke has waited; sleeping only advances this
        self.password_in_logs = False
        self.env_text = ""

    # The runner -------------------------------------------------------------------

    def run(self, cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        args = tuple(cmd)
        self.calls.append(args)
        self.cwds.append(cwd.name)
        if self.fail_on is not None and args[: len(self.fail_on)] == self.fail_on:
            return smoke.Result(1, "", "simulated failure")
        if args[:2] == ("docker", "ps"):
            return smoke.Result(0, "\n".join(self.containers), "")
        if args[:3] == ("docker", "volume", "ls"):
            return smoke.Result(0, "\n".join(self.volumes), "")
        if args[0] == "sudo":
            return smoke.Result(0, "", "")
        if args[:2] == ("sh", "-c") and "pg_dump" in args[2]:
            assert args[2].startswith("(umask 077; ")  # a database dump is private
            target = args[2].rsplit(" > ", 1)[1].removesuffix(")")
            assert target in ("pre-upgrade.dump", "post-upgrade.dump")
            (cwd / target).write_bytes(self.dump.encode("latin-1"))
            if target == "pre-upgrade.dump":
                self.backed_up_marker = self.marker
            return smoke.Result(0, "", "")
        if args[:2] == ("sh", "-c") and "pg_isready" in args[2]:
            assert "-h 127.0.0.1" in args[2]  # TCP: the init server listens on the socket only
            self.tcp_ready = True
            return smoke.Result(0, "", "")
        if args[:2] == ("sh", "-c") and "CREATE ROLE" in args[2]:
            if not self.tcp_ready:  # still the socket-only server PostgreSQL inits with
                return smoke.Result(2, "", "server closed the connection unexpectedly")
            self.roles_created = True
            return smoke.Result(0, "", "")
        if args[:2] == ("sh", "-c") and "pg_restore" in args[2]:
            assert args[2].endswith(" < pre-upgrade.dump") and (cwd / "pre-upgrade.dump").is_file()
            if self.restore_rc != 0 or not self.roles_created:  # grants name the roles
                return smoke.Result(1, "", 'role "novafabric_app" does not exist')
            self.restored, self.marker = True, self.backed_up_marker
            return smoke.Result(0, "", "")
        if args[:2] == ("sh", "-c") and "docker compose" not in args[2]:
            return smoke.Result(0, "", "")  # a replaced command (``true``) in a test
        if args[:3] == ("docker", "volume", "rm"):
            self.removed_volumes.append(args[3])
            self.marker, self.later_table = None, False  # the database goes with its volume
            return smoke.Result(0, "", "")
        if "compose_preflight.py" in args:
            self.env_text = (cwd / ".env").read_text(encoding="utf-8")
            if self.preflight_rc == 0 and self.running:  # the old stack holds the port
                return smoke.Result(
                    1, "FAIL  port:127.0.0.1:4321  127.0.0.1:4321 is in use\n"
                    "  12 pass, 0 warn, 1 fail, 0 skip\n", "")
            line = "  13 pass, 0 warn, 0 fail, 0 skip" if self.preflight_rc == 0 else "FAIL  port"
            return smoke.Result(self.preflight_rc, line + "\n", "")
        assert args[:2] == ("docker", "compose"), args
        if not (cwd / ".env").is_file():  # the password is a required variable
            return smoke.Result(1, "", "required variable NOVA_POSTGRES_PASSWORD is missing")
        return self.compose(args[2:])

    def compose(self, args: tuple[str, ...]) -> Any:
        ok = smoke.Result(0, "", "")
        if args[0] in ("config", "pull"):
            return ok
        if args[0] == "up":
            self.running = True
            return ok
        if args[0] == "restart":
            if self.logs_after_restart is not None:
                self.logs = self.logs_after_restart
            return ok
        if args[0] == "down":
            self.running = False
            if "-v" in args or self.lose_marker_on_down:
                self.marker = None
            return ok
        if args[:3] == ("ps", "--format", "json"):
            rows = {}
            for service, url, port in self.publishers:
                rows.setdefault(service, {"Service": service, "Publishers": []})["Publishers"].append(
                    {"URL": url, "TargetPort": port or 5432, "PublishedPort": port}
                )
            if self.ndjson:
                return smoke.Result(0, "\n".join(json.dumps(r) for r in rows.values()), "")
            return smoke.Result(0, json.dumps(list(rows.values())), "")
        if args[0] == "logs":
            text = self.logs
            if self.password_in_logs:
                text += "postgres-1  | " + self.env_text.split("=", 1)[1].split("\n", 1)[0] + "\n"
            return smoke.Result(0, text, "")
        if args[0] == "ps":
            return smoke.Result(0, "nova running\n", "")
        if args[:4] == ("exec", "-T", "nova", "cat"):
            token = self.tokens[0] if len(self.tokens) == 1 else self.tokens.pop(0)
            return smoke.Result(0, token + "\n", "")
        if args[:5] == ("exec", "-T", "nova", "nova", "seal"):
            return ok
        if args[:5] == ("exec", "-T", "nova", "nova", "capture"):
            self.captured = True
            run_id = self.run_ids[min(len(self.captured_ids), len(self.run_ids) - 1)]
            self.captured_ids.append(run_id)
            # the first capture is listed at once: the runs index is still empty
            self.stale_reads = self.index_lag if len(self.captured_ids) > 1 else 0
            return smoke.Result(0, self.capture_out.format(run_id=run_id), "")
        if args[:5] == ("exec", "-T", "nova", "nova", "verify"):
            return smoke.Result(0, self.verify_out, "")
        if args[:4] == ("exec", "-T", "postgres", "psql"):
            sql = args[-1]
            if smoke._LATER_TABLE in sql:
                if sql.startswith("CREATE TABLE"):
                    self.later_table = True
                    return ok
                assert sql.startswith("SELECT to_regclass(") and sql.endswith("IS NULL")
                return smoke.Result(0, "f\n" if self.later_table else "t\n", "")
            if sql.startswith("CREATE TABLE"):
                self.marker = sql.rsplit("'", 2)[1]
                return ok
            return smoke.Result(0, (self.marker or "") + "\n", "")
        raise AssertionError(f"unexpected docker compose {args}")

    # The HTTP client --------------------------------------------------------------

    def http(self, url: str, token: str | None) -> tuple[int, str]:
        if not self.running:
            return 0, "connection refused"
        path = url.split(":4321", 1)[1]
        if path in ("/livez", "/readyz"):
            return 200, "ok"
        assert path == "/api/runs"
        if token != TOKEN:
            return self.unauth_status if token is None else 401, ""
        indexed = self.captured_ids
        if self.stale_reads > 0:
            self.stale_reads -= 1
            indexed = indexed[:-1]
        runs = [{"run_id": r} for r in indexed] if self.lists_runs else []
        return self.list_status, json.dumps({"runs": runs})

    def sleep(self, seconds: float) -> None:
        self.clock += seconds

    def compose_calls(self) -> list[tuple[str, ...]]:
        return [c[2:] for c in self.calls if c[:2] == ("docker", "compose")]


def _run(bundle: Path, host: FakeHost, tmp_path: Path, **kw: Any) -> tuple[int, str, Any]:
    out = io.StringIO()
    kw.setdefault("run", host.run)
    kw.setdefault("sleep", host.sleep)
    kw.setdefault("monotonic", lambda: host.clock)
    s = smoke.Smoke(
        bundle=bundle, workdir=tmp_path / "work", http=host.http,
        out=lambda line: print(line, file=out), **kw,
    )
    rc = s.main()
    return rc, out.getvalue(), s


def _failed(text: str) -> list[str]:
    return [line.split()[1] for line in text.splitlines() if line.startswith("FAIL")]


# --- The whole run ----------------------------------------------------------------


def test_a_healthy_deployment_passes_every_check(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 0, out
    assert _failed(out) == []
    assert f"Compose bundle {VERSION}: every check passed" in out
    calls = host.compose_calls()
    # restart, then a stop that keeps the volumes, then a start, then the cleanup
    order = [c[0] for c in calls if c[0] in ("restart", "down", "up")]
    assert order == ["up", "restart", "up", "down", "up", "down"]
    assert calls[-1] == ("down", "-v", "--remove-orphans")
    assert [c for c in calls if c[0] == "down"][0] == ("down",)
    for name in ("restart", "up-again", "verify", "logs", "restart-logs", "up-again-logs",
                 "startup", "restart-startup", "up-again-startup", "port", "auth", "teardown"):
        assert f"PASS  {name} " in out


def test_env_file_is_private_and_names_the_data_dir(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    _run(bundle, host, tmp_path, keep=True)
    env = tmp_path / "work" / f"novafabric-compose-{VERSION}" / ".env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("NOVA_POSTGRES_PASSWORD=") and len(lines[0]) == 23 + 64
    assert lines[1] == f"NOVA_DATA_DIR={tmp_path / 'work' / 'data'}"
    assert (tmp_path / "work" / "data" / "capsules").is_dir()
    assert (tmp_path / "work" / "data" / "nova").is_dir()


def test_keep_leaves_the_stack_and_volumes(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path, keep=True)
    assert rc == 0, out
    assert ("down", "-v", "--remove-orphans") not in host.compose_calls()


def test_sudo_chown_gives_the_data_dir_to_the_container_user(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smoke.os, "getuid", lambda: 1001)
    host = FakeHost()
    _run(bundle, host, tmp_path, sudo_chown=True)
    assert ("sudo", "chown", "-R", "1000:1000", str(tmp_path / "work" / "data")) in host.calls


# --- What it refuses to touch -------------------------------------------------------


@pytest.mark.parametrize(
    ("containers", "volumes"),
    [(["novafabric-nova-1"], []), ([], ["novafabric_pg-data"]), ([], ["novafabric_kuzu-data"])],
)
def test_an_existing_deployment_is_never_touched(
    bundle: Path, tmp_path: Path, containers: list[str], volumes: list[str]
) -> None:
    host = FakeHost()
    host.containers, host.volumes = containers, volumes
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["clean-host"]
    assert host.compose_calls() == []  # no up, and above all no down -v
    assert not (tmp_path / "work" / f"novafabric-compose-{VERSION}").exists()


def _rewrite(bundle: Path, edit: Any) -> None:
    with tarfile.open(bundle, "r:gz") as tar:
        members = [(m, tar.extractfile(m).read() if m.isfile() else None) for m in tar]  # type: ignore[union-attr]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for m, data in edit(members):
            tar.addfile(m, io.BytesIO(data) if data is not None else None)
    bundle.write_bytes(buf.getvalue())


def test_a_changed_file_fails_the_checksums(bundle: Path, tmp_path: Path) -> None:
    def edit(members: list[Any]) -> list[Any]:
        out = []
        for m, data in members:
            if m.name.endswith("/compose.yaml"):
                data = data.replace(b"127.0.0.1:4321", b"0.0.0.0:4321")
                m.size = len(data)
            out.append((m, data))
        return out

    _rewrite(bundle, edit)
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["sha256sums"]
    assert "compose.yaml: checksum does not match" in out
    assert not any(c[0] in ("pull", "up") for c in host.compose_calls())


@pytest.mark.parametrize("kind", ["symlink", "traversal", "second-top"])
def test_an_unsafe_archive_is_not_unpacked(bundle: Path, tmp_path: Path, kind: str) -> None:
    def edit(members: list[Any]) -> list[Any]:
        top = members[0][0].name.split("/", 1)[0]
        extra = tarfile.TarInfo(
            {"symlink": f"{top}/link", "traversal": f"{top}/../escape",
             "second-top": "novafabric-compose-9.9.9/compose.yaml"}[kind]
        )
        if kind == "symlink":
            extra.type, extra.linkname = tarfile.SYMTYPE, "/etc/passwd"
            return [*members, (extra, None)]
        extra.size = 1
        return [*members, (extra, b"x")]

    _rewrite(bundle, edit)
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["unpack"]
    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "work" / "novafabric-compose-9.9.9").exists()
    assert host.compose_calls() == []


# --- What counts as a failure -------------------------------------------------------


def test_a_failing_preflight_stops_before_anything_starts(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.preflight_rc = 1
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["preflight"]
    assert "FAIL  port" in out
    assert not any(c[0] == "up" for c in host.compose_calls())


@pytest.mark.parametrize(
    "publishers",
    [
        [("nova", "0.0.0.0", 4321)],
        [("nova", "127.0.0.1", 4321), ("nova", "0.0.0.0", 4321)],  # also public
        [("nova", "127.0.0.1", 4321), ("postgres", "0.0.0.0", 5432)],
        [],
    ],
)
def test_any_published_port_but_the_loopback_dashboard_fails(
    bundle: Path, tmp_path: Path, publishers: list[tuple[str, str, int]]
) -> None:
    host = FakeHost()
    host.publishers = publishers
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["port"]
    assert host.compose_calls()[-1] == ("down", "-v", "--remove-orphans")


def test_the_older_json_array_form_of_compose_ps_is_read(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.ndjson = False
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 0, out


def test_an_api_that_answers_without_a_token_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.unauth_status = 200
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["auth"]
    assert "without a token answered 200" in out


@pytest.mark.parametrize("split", [0, 5, 21, 31, 38, 43])
def test_a_token_in_the_logs_fails_even_when_the_banner_wraps_it(
    bundle: Path, tmp_path: Path, split: int
) -> None:
    host = FakeHost()
    host.logs = f"nova-1  | │ http://0.0.0.0:4321/dashboard?token={TOKEN[:split]} │\n" \
        f"nova-1  | │ {TOKEN[split:]} │\n"
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    # Not fatal: every later check still runs, and the logs are read again after
    # each restart.
    assert _failed(out) == ["logs", "restart-logs", "up-again-logs"]
    assert "docker compose logs contain the token" in out
    assert "PASS  up-again " in out
    assert TOKEN not in out


def test_the_password_in_the_logs_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.password_in_logs = True
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["logs", "restart-logs", "up-again-logs"]
    assert "contain the password" in out


def test_a_token_logged_only_after_a_restart_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.logs_after_restart = f"nova-1 | open /dashboard?token={TOKEN}\n"
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["restart-logs", "up-again-logs"]
    assert "PASS  logs " in out


@pytest.mark.parametrize("version", ["0.110.0", "0.109.0"])
def test_releases_that_print_their_token_warn_instead_of_failing(
    tmp_path: Path, version: str
) -> None:
    host = FakeHost()
    host.logs = f"nova-1 | open http://0.0.0.0:4321/dashboard?token={TOKEN}\n"
    rc, out, _ = _run(_build(tmp_path, version), host, tmp_path)
    assert rc == 0, out
    assert f"WARN  logs             docker compose logs contain the token: {version}" in out
    assert TOKEN not in out


def test_an_older_release_still_fails_on_the_password(tmp_path: Path) -> None:
    host = FakeHost()
    host.logs = f"nova-1 | token={TOKEN}\n"
    host.password_in_logs = True
    rc, out, _ = _run(_build(tmp_path, "0.110.0"), host, tmp_path)
    assert rc == 1
    assert "contain the password and the token" in out


@pytest.mark.parametrize(
    "line",
    [
        "nova-1 | warning: TV-5 router failed to mount: [Errno 30] Read-only file system: '.nova'",
        "nova-1 | warning: TV-5 router failed to mount: KeyError",
        "nova-1 | PermissionError: [Errno 13] Permission denied: '/home/nova'",
        "nova-1 | OSError: [Errno 28] No space left on device",
        "nova-1 | Traceback (most recent call last):",
    ],
)
def test_a_startup_error_in_the_logs_fails_though_the_service_is_healthy(
    bundle: Path, tmp_path: Path, line: str
) -> None:
    host = FakeHost()
    host.logs += line + "\n"
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["startup", "restart-startup", "up-again-startup"]
    assert "PASS  up-again " in out  # not fatal


def test_a_capture_without_a_run_id_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.capture_out = "Capsule written\n"
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["capture"]


def test_an_unsigned_capsule_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.verify_out = "No .seal/ directory found\n"
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["verify"]


def test_a_capsule_the_dashboard_does_not_list_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.lists_runs = False
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["verify"]
    assert "is not listed by GET /api/runs" in out
    assert host.clock == smoke.LIST_WAIT_SECONDS  # waited the whole bound, no longer


def test_a_run_list_that_fails_is_not_retried(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    health_and_auth = smoke.Smoke.health_and_auth

    def then_the_list_breaks(self: Any, name: str, token: str) -> None:
        health_and_auth(self, name, token)
        host.list_status = 500

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(smoke.Smoke, "health_and_auth", then_the_list_breaks)
        rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["verify"]
    assert "is not listed by GET /api/runs (500)" in out
    assert host.clock == 0


def test_an_upgrade_waits_for_the_runs_index_to_list_a_new_capture(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    host.index_lag = 3
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle)
    assert rc == 0, out
    assert "PASS  upgrade-verify " in out
    assert "PASS  rollback-verify " in out
    assert 0 < host.clock < smoke.LIST_WAIT_SECONDS


def test_a_token_that_changes_across_a_restart_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.tokens = [TOKEN, TOKEN.swapcase()]
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["restart"]
    assert "changed" in out


def test_a_database_that_does_not_survive_down_and_up_fails(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.lose_marker_on_down = True
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["up-again-db"]
    assert "PASS  restart " in out  # a restart keeps the row; the down loses it


@pytest.mark.parametrize("step", [("pull",), ("up",), ("restart",), ("config",)])
def test_a_failing_compose_command_fails_and_still_cleans_up(
    bundle: Path, tmp_path: Path, step: tuple[str, ...]
) -> None:
    host = FakeHost()
    host.fail_on = ("docker", "compose", *step)
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert len(_failed(out)) == 1
    assert "simulated failure" in out
    assert host.compose_calls()[-1] == ("down", "-v", "--remove-orphans")


@pytest.mark.parametrize("split", [None, 7, 30])
def test_diagnostics_never_print_the_token_or_the_password(
    bundle: Path, tmp_path: Path, split: int | None
) -> None:
    host = FakeHost()
    host.unauth_status = 200  # fatal after the token was read
    host.logs = (
        f"nova-1 | token={TOKEN}\n" if split is None
        else f"nova-1 | token={TOKEN[:split]}\nnova-1 | {TOKEN[split:]}\n"
    )
    host.password_in_logs = True
    rc, out, s = _run(bundle, host, tmp_path)
    assert rc == 1
    assert "--- docker compose logs" in out
    assert TOKEN not in out
    assert TOKEN[:12] not in out and TOKEN[-12:] not in out
    password = s.secrets_seen[0]
    assert len(password) == 64 and password not in out
    assert "<redacted>" in out


def test_cli_requires_a_workdir(bundle: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        smoke.main([str(bundle)])
    assert exc.value.code == 2


def test_a_workdir_that_is_not_empty_is_refused(bundle: Path, tmp_path: Path) -> None:
    (tmp_path / "work" / "data").mkdir(parents=True)
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["unpack"]
    assert "is not empty" in out
    assert not any(c[0] == "sudo" for c in host.calls)


@pytest.mark.parametrize(
    ("sums", "message"),
    [
        ("", "does not list exactly"),
        ("not a checksum line", "malformed SHA256SUMS line"),
        ("drop-env", "unlisted: ['env.example']"),
    ],
)
def test_sha256sums_must_list_every_file_well_formed(
    bundle: Path, tmp_path: Path, sums: str, message: str
) -> None:
    def edit(members: list[Any]) -> list[Any]:
        out = []
        for m, data in members:
            if m.name.endswith("/SHA256SUMS"):
                if sums == "drop-env":
                    data = b"".join(
                        line + b"\n" for line in data.splitlines() if b"env.example" not in line
                    )
                else:
                    data = sums.encode()
                m.size = len(data)
            out.append((m, data))
        return out

    _rewrite(bundle, edit)
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["sha256sums"]
    assert message in out


def test_commands_run_without_compose_environment_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "prod")
    monkeypatch.setenv("COMPOSE_FILE", "/srv/prod/compose.yaml")
    monkeypatch.setenv("DOCKER_HOST", "unix:///run/docker.sock")
    res = smoke.run_command(["env"], tmp_path, 10)
    assert res.returncode == 0
    assert "COMPOSE_" not in res.stdout
    assert "DOCKER_HOST=unix:///run/docker.sock" in res.stdout



# --- Upgrade and roll-back --------------------------------------------------------

OLD = "0.110.0"


@pytest.fixture
def old_bundle(tmp_path: Path) -> Path:
    (tmp_path / "old").mkdir()
    return _build(tmp_path / "old", OLD)


def _upgrade(bundle: Path, old: Path, host: FakeHost, tmp_path: Path) -> tuple[int, str, Any]:
    return _run(bundle, host, tmp_path, upgrade_from=old)


def test_an_upgrade_and_roll_back_follow_the_readme(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    rc, out, _ = _upgrade(bundle, old_bundle, host, tmp_path)
    assert rc == 0, out
    assert _failed(out) == []
    assert f"Compose bundle upgrade {OLD} -> {VERSION} and roll-back: every check passed" in out
    old_dir, new_dir = f"novafabric-compose-{OLD}", f"novafabric-compose-{VERSION}"
    steps = [
        (c[2], cwd) for c, cwd in zip(host.calls, host.cwds, strict=True)
        if c[:2] == ("docker", "compose") and c[2] in ("up", "down", "pull")
    ]
    assert steps == [
        ("pull", old_dir), ("up", old_dir),  # install the old release
        ("down", old_dir), ("pull", new_dir), ("up", new_dir),  # upgrade
        ("down", new_dir), ("up", old_dir),  # roll back
        ("down", old_dir), ("up", old_dir), ("up", old_dir),  # restore: PostgreSQL, then all
        ("down", old_dir),  # teardown
    ]
    downs = [c for c in host.compose_calls() if c[0] == "down"]
    assert downs[:3] == [("down",)] * 3  # no keeps-data stop deletes volumes
    for name in ("backup", "upgrade-preflight", "upgrade", "upgrade-verify", "rollback",
                 "upgrade-startup", "rollback", "rollback-capsule", "restored"):
        assert f"PASS  {name} " in out
    assert "the port check fails while the old stack runs" in out
    dump = tmp_path / "work" / old_dir / "pre-upgrade.dump"  # where the README's command puts it
    assert dump.read_bytes().startswith(b"PGDMP")


def test_the_restore_runs_even_when_the_old_release_starts_without_it(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    """An old release that starts on the newer schema must not leave the restore untested."""
    host = FakeHost()
    rc, out, _ = _upgrade(bundle, old_bundle, host, tmp_path)
    assert rc == 0, out
    assert "PASS  rollback-up " in out  # it did start
    assert host.restored and host.removed_volumes == ["novafabric_pg-data"]
    for name in ("restore-save", "restore-volume", "restore-db", "restore-up", "restore-state",
                 "restored", "restored-capsule", "rollback-verify"):
        assert f"PASS  {name} " in out


def test_a_database_the_restore_did_not_replace_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    """The volume survives and ``pg_restore`` still says 0: the row from before the backup is
    there either way, so only the table written after it can tell."""
    host = FakeHost()
    real = host.run

    def run(cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        if tuple(cmd[:3]) == ("docker", "volume", "rm"):
            return smoke.Result(0, "", "")
        return real(cmd, cwd, timeout)

    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=run)
    assert rc == 1
    assert "PASS  restore-db " in out
    assert _failed(out) == ["restore-state"]


@pytest.mark.parametrize(
    "name",
    ["_BACKUP_COMMAND", "_SAVE_COMMAND", "_WAIT_COMMAND", "_ROLES_COMMAND", "_RESTORE_COMMAND"],
)
def test_backup_and_restore_are_the_readme_commands(name: str) -> None:
    """The smoke runs the README's lines verbatim, so the two cannot drift."""
    readme = (REPO_ROOT / "deploy" / "docker" / "release" / "README.md").read_text()
    assert getattr(smoke, name) in readme


def test_the_new_bundle_gets_the_old_env_file_privately(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    _run(bundle, host, tmp_path, upgrade_from=old_bundle, keep=True)
    old_env = tmp_path / "work" / f"novafabric-compose-{OLD}" / ".env"
    new_env = tmp_path / "work" / f"novafabric-compose-{VERSION}" / ".env"
    assert new_env.read_bytes() == old_env.read_bytes()
    assert stat.S_IMODE(new_env.stat().st_mode) == 0o600


def test_another_preflight_failure_during_the_upgrade_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost()
    real = host.run

    def run(cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        res = real(cmd, cwd, timeout)
        if "compose_preflight.py" in cmd and host.running:
            return smoke.Result(1, res.stdout + "FAIL  env-file  .env is mode 0644\n", "")
        return res

    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=run)
    assert rc == 1
    assert _failed(out) == ["upgrade-preflight"]
    assert "env-file" in out


def test_a_startup_error_is_a_warning_only_in_the_release_being_replaced(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    host.logs += "nova-1 | warning: TV-5 router failed to mount: [Errno 13] Permission denied\n"
    rc, out, _ = _upgrade(bundle, old_bundle, host, tmp_path)
    assert rc == 1
    assert "WARN  startup " in out and "WARN  rollback-startup " in out
    assert _failed(out) == ["upgrade-startup"]


def test_the_same_version_twice_is_refused(bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    other = tmp_path / "copy"
    other.mkdir()
    same = other / bundle.name
    same.write_bytes(bundle.read_bytes())
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=same)
    assert rc == 1
    assert _failed(out) == ["upgrade-unpack"]
    assert "must be different versions" in out


def test_a_token_lost_in_the_upgrade_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    host.tokens = [TOKEN, "Z" * 43]  # the first read is the old release's, the next differs
    rc, out, _ = _upgrade(bundle, old_bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["upgrade"]
    assert "Z" * 43 not in out


def test_data_lost_in_the_upgrade_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    host.lose_marker_on_down = True
    rc, out, _ = _upgrade(bundle, old_bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["upgrade-db"]


def test_a_backup_that_is_not_a_dump_stops_before_the_upgrade(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    host.dump = "pg_dump: error: connection refused"
    rc, out, _ = _upgrade(bundle, old_bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["backup"]
    assert not any(cwd == f"novafabric-compose-{VERSION}" for cwd in host.cwds)


def _fail_up(host: FakeHost, *which: int) -> Any:
    """A runner whose n-th ``docker compose up`` calls (1-based) fail."""
    real = host.run
    ups = 0

    def run(cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        nonlocal ups
        if tuple(cmd[:3]) == ("docker", "compose", "up"):
            ups += 1
            if ups in which:
                host.logs += "nova-1  | relation runs_y2024q1 already exists\n"
                return smoke.Result(1, "", "dependency failed to start: nova is unhealthy")
        return real(cmd, cwd, timeout)

    return run


def test_a_roll_back_that_needs_the_backup_restores_it(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    # old install, upgrade, then the roll-back start fails
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=_fail_up(host, 3))
    assert rc == 0, out
    assert "WARN  rollback-up " in out and "restoring the pre-upgrade backup" in out
    assert "already exists" in out  # the reason, from the nova log
    assert host.removed_volumes == ["novafabric_pg-data"]
    assert host.restored
    pg_up = next(i for i, c in enumerate(host.calls) if c[2:3] == ("up",) and c[-1] == "postgres")
    restore = next(i for i, c in enumerate(host.calls) if c[:2] == ("sh", "-c") and "pg_restore" in c[2])
    rm = host.calls.index(("docker", "volume", "rm", "novafabric_pg-data"))
    wait = next(i for i, c in enumerate(host.calls) if c[:2] == ("sh", "-c") and "pg_isready" in c[2])
    roles = next(i for i, c in enumerate(host.calls) if c[:2] == ("sh", "-c") and "CREATE ROLE" in c[2])
    # a fresh volume, only PostgreSQL started, ready over TCP, the roles, then the restore
    assert rm < pg_up < wait < roles < restore
    for name in ("restore-save", "restore-volume", "restore-db", "restore-up", "restore-state",
                 "restored", "restored-capsule", "rollback-verify"):
        assert f"PASS  {name} " in out
    assert host.roles_created
    assert (tmp_path / "work" / f"novafabric-compose-{OLD}" / "post-upgrade.dump").is_file()
    # the rolled-back release captured again: three different capsules in all
    assert host.captured_ids == [RUN_ID, *LATER_RUN_IDS]


def test_a_failed_restore_fails(bundle: Path, old_bundle: Path, tmp_path: Path) -> None:
    host = FakeHost()
    host.restore_rc = 1
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=_fail_up(host, 3))
    assert rc == 1
    assert _failed(out) == ["restore-db"]


def test_a_roll_back_that_fails_even_after_the_restore_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=_fail_up(host, 3, 5))
    assert rc == 1
    assert _failed(out) == ["restore-up"]
    assert "PASS  upgrade-done " in out


TV5 = "nova-1 | warning: TV-5 router failed to mount: [Errno 13] Permission denied\n"


def _logs_per_stack(host: FakeHost, after_roll_back: str) -> Any:
    """Each stack logs its own lines: the old release ``TV5``, the new one nothing.

    ``down`` removes the containers and their logs; the roll-back start adds
    ``after_roll_back`` to the old release's lines.
    """
    real = host.run
    clean = host.logs
    host.logs = clean + TV5

    def run(cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        res = real(cmd, cwd, timeout)
        if tuple(cmd[:3]) == ("docker", "compose", "down") and res.returncode == 0:
            back_to_old = cwd.name.endswith(VERSION)  # the new stack stopped: roll-back
            host.logs = clean + (TV5 + after_roll_back if back_to_old else "")
        return res

    return run


def test_the_old_releases_own_startup_errors_are_its_baseline(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle,
                      run=_logs_per_stack(host, ""))
    assert rc == 0, out
    assert "WARN  startup " in out
    assert "PASS  upgrade-startup " in out
    assert "WARN  rollback-startup " in out and "all logged before the upgrade" in out


def test_a_startup_error_only_after_the_roll_back_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    run = _logs_per_stack(host, "nova-1 | Traceback (most recent call last):\n")
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=run)
    assert rc == 1
    assert "WARN  startup " in out
    assert _failed(out) == ["rollback-startup"]
    assert "Traceback" in out


def test_a_clean_old_release_that_logs_an_error_after_the_roll_back_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    real = host.run

    def run(cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        res = real(cmd, cwd, timeout)
        if tuple(cmd[:3]) == ("docker", "compose", "down") and cwd.name.endswith(VERSION):
            host.logs += "nova-1 | Traceback (most recent call last):\n"  # after the switch back
        return res

    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=run)
    assert rc == 1
    assert "PASS  startup " in out
    # the fake keeps the line in its logs, so the start after the restore reports it too
    assert _failed(out) == ["rollback-startup", "restored-startup"]


def test_bundles_passed_the_wrong_way_round_are_refused(
    bundle: Path, old_bundle: Path, tmp_path: Path
) -> None:
    host = FakeHost()
    rc, out, _ = _run(old_bundle, host, tmp_path, upgrade_from=bundle)
    assert rc == 1
    assert _failed(out) == ["upgrade-unpack"]
    assert "is not newer than" in out
    assert "PASS  teardown " in out  # .env was copied first, so the cleanup could run


def test_a_bad_new_bundle_still_tears_down_the_old_stack(
    bundle: Path, old_bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost()
    real_sums = smoke.Smoke.sums

    def sums(self: Any, label: str = "sha256sums") -> None:
        if label == "upgrade-sums":
            self.fatal(label, "SHA256SUMS does not match")
        real_sums(self, label)

    monkeypatch.setattr(smoke.Smoke, "sums", sums)
    rc, out, _ = _upgrade(bundle, old_bundle, host, tmp_path)
    assert rc == 1
    assert _failed(out) == ["upgrade-sums"]
    assert "PASS  teardown " in out
    assert host.compose_calls()[-1] == ("down", "-v", "--remove-orphans")


def test_a_restore_without_the_roles_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost()
    monkeypatch.setattr(smoke, "_ROLES_COMMAND", "true")
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=_fail_up(host, 3))
    assert rc == 1
    assert _failed(out) == ["restore-db"]


def test_a_restore_that_does_not_wait_for_tcp_fails(
    bundle: Path, old_bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost()
    monkeypatch.setattr(smoke, "_WAIT_COMMAND", "true")
    rc, out, _ = _run(bundle, host, tmp_path, upgrade_from=old_bundle, run=_fail_up(host, 3))
    assert rc == 1
    assert _failed(out) == ["restore-roles"]
    assert "PASS  teardown " in out
