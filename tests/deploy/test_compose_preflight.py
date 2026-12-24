"""Unit tests for ``scripts/compose_preflight.py`` (the Compose deployment preflight, #232).

Hermetic: no Docker, no network. Every host probe (``docker`` commands, the
port connect, free disk) is replaced by a fake through ``run_preflight``'s
keyword hooks or ``monkeypatch``; files live in ``tmp_path``. The safety
properties pinned here: a secret value is never printed, nothing on disk
changes, only read-only ``docker`` commands run, and the exit code is 1 only
when a check FAILs.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
import socket
import stat
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "compose_preflight.py"
SOURCE_COMPOSE = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"
RELEASE_TEMPLATE = REPO_ROOT / "deploy" / "docker" / "release" / "compose.yaml"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


cp = _load("compose_preflight", SCRIPT)

GOOD_SECRET = "a3" * 32  # 64 hex chars, like compose_bootstrap.py writes
DIGEST = "sha256:" + "c" * 64

BUNDLE_COMPOSE = f"""\
# A rendered single-host bundle, reduced to what the preflight reads.
name: novafabric

services:

  postgres:
    image: postgres:16-alpine@{DIGEST}
    environment:
      POSTGRES_PASSWORD: ${{NOVA_POSTGRES_PASSWORD:?NOVA_POSTGRES_PASSWORD is not set}}

  nova:
    image: ghcr.io/mskazemi/novafabric:0.110.0@{DIGEST}
    ports:
      - "127.0.0.1:4321:4321"
    environment:
      NOVAFABRIC_POSTGRES_DSN: postgresql://nova:${{NOVA_POSTGRES_PASSWORD:?unset}}@postgres:5432/nova
    volumes:
      - ${{NOVA_DATA_DIR:-${{HOME}}/novafabric-data}}/capsules:/data/capsules

  extra:
    profiles: [prod]
    image: nats:2.10-alpine
    ports:
      - "127.0.0.1:4222:4222"

volumes:
  pg-data:
"""


class FakeDocker:
    """Answers the two read-only docker commands; records every argv."""

    def __init__(
        self,
        info: str | None = "29.1.0|/var/lib/docker|linux|x86_64",
        compose: str | None = "2.29.7",
        info_rc: int = 0,
        compose_rc: int = 0,
    ) -> None:
        self.info, self.compose = info, compose
        self.info_rc, self.compose_rc = info_rc, compose_rc
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> tuple[int, str] | None:
        self.calls.append(list(argv))
        if argv[:2] == ["docker", "info"]:
            return None if self.info is None else (self.info_rc, self.info)
        if argv[:3] == ["docker", "compose", "version"]:
            return None if self.compose is None else (self.compose_rc, self.compose)
        raise AssertionError(f"unexpected command {argv}")


def _free_port_probe(address: str, port: int) -> int:
    return errno.ECONNREFUSED


def _plenty(path: Path) -> int:
    return 100 << 30


def _which_docker(name: str) -> str | None:
    return "/usr/bin/docker" if name == "docker" else None


@pytest.fixture
def deployment(tmp_path: Path) -> dict[str, Path]:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    compose = bundle / "compose.yaml"
    compose.write_text(BUNDLE_COMPOSE, encoding="utf-8")
    env = bundle / ".env"
    env.write_text(f"NOVA_POSTGRES_PASSWORD={GOOD_SECRET}\n", encoding="utf-8")
    env.chmod(0o600)
    data = tmp_path / "data"
    for sub in ("capsules", "nova"):
        (data / sub).mkdir(parents=True)
        (data / sub).chmod(0o777)  # writable by uid 1000 whatever uid runs the test
    return {"compose": compose, "env": env, "data": data, "root": tmp_path}


def _run(deployment: dict[str, Path], **overrides: object) -> list[object]:
    kwargs: dict[str, object] = {
        "environ": {"HOME": str(deployment["root"])},
        "run": FakeDocker(),
        "which": _which_docker,
        "probe": _free_port_probe,
        "free": _plenty,
        "data_dir": deployment["data"],
    }
    kwargs.update(overrides)
    return cp.run_preflight(deployment["compose"], **kwargs)


def _by_name(results: list[object]) -> dict[str, object]:
    return {r.name: r for r in results}


def _statuses(results: list[object]) -> dict[str, str]:
    return {r.name: r.status for r in results}


# ── The happy path ───────────────────────────────────────────────────────────


def test_a_complete_deployment_has_no_failure(deployment: dict[str, Path]) -> None:
    results = _run(deployment)
    statuses = _statuses(results)
    assert "FAIL" not in statuses.values(), cp.render(results)
    assert statuses["secret:NOVA_POSTGRES_PASSWORD"] == "PASS"
    assert statuses["port:127.0.0.1:4321"] == "PASS"
    assert statuses["image:nova"] == "PASS"
    assert statuses["env-file"] == "PASS"
    assert statuses["data-dir"] == "PASS"
    # The prod-profile service is not active without --profile.
    assert "image:extra" not in statuses
    assert "port:127.0.0.1:4222" not in statuses


def test_main_exits_zero_without_failure_and_one_with_one(
    deployment: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cp, "_run", FakeDocker())
    monkeypatch.setattr(cp, "_connect_probe", _free_port_probe)
    monkeypatch.setattr(cp, "_disk_free", _plenty)
    monkeypatch.setattr(cp.shutil, "which", _which_docker)
    monkeypatch.delenv("NOVA_POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("COMPOSE_PROFILES", raising=False)
    argv = ["--compose-file", str(deployment["compose"]), "--data-dir", str(deployment["data"])]
    assert cp.main(argv) == 0
    out = capsys.readouterr().out
    assert "Compose deployment preflight (read-only)" in out
    assert "0 fail" in out

    deployment["env"].chmod(0o644)
    assert cp.main([*argv, "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    env_check = next(c for c in payload["checks"] if c["name"] == "env-file")
    assert env_check["status"] == "FAIL"
    assert env_check["fix"].startswith("chmod 600 ")


def test_warn_alone_does_not_fail_the_exit_code(
    deployment: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cp, "_run", FakeDocker())
    monkeypatch.setattr(cp, "_connect_probe", _free_port_probe)
    monkeypatch.setattr(cp, "_disk_free", lambda path: 2 << 30)  # 2 GiB: WARN, not FAIL
    monkeypatch.setattr(cp.shutil, "which", _which_docker)
    monkeypatch.delenv("NOVA_POSTGRES_PASSWORD", raising=False)
    argv = ["--compose-file", str(deployment["compose"]), "--data-dir", str(deployment["data"])]
    assert cp.main(argv) == 0
    assert "WARN  disk:data" in capsys.readouterr().out


def test_negative_min_free_is_a_usage_error(deployment: dict[str, Path]) -> None:
    with pytest.raises(SystemExit) as exc:
        cp.main(["--compose-file", str(deployment["compose"]), "--min-free-gib", "-1"])
    assert exc.value.code == 2


# ── Docker, Compose, architecture ────────────────────────────────────────────


def test_no_docker_cli_fails_and_skips_the_daemon_checks(deployment: dict[str, Path]) -> None:
    fake = FakeDocker()
    results = _statuses(_run(deployment, which=lambda name: None, run=fake))
    assert results["docker"] == "FAIL"
    assert results["docker-daemon"] == "SKIP"
    assert results["compose"] == "SKIP"
    assert fake.calls == []


@pytest.mark.parametrize(
    ("fake", "expected"),
    [
        (FakeDocker(info=None), "FAIL"),  # binary vanished / timed out
        (FakeDocker(info_rc=1, info="permission denied"), "FAIL"),
        (FakeDocker(info="29.1.0|C:\\docker|windows|x86_64"), "FAIL"),
        (FakeDocker(info="garbage"), "WARN"),
    ],
)
def test_daemon_problems(deployment: dict[str, Path], fake: FakeDocker, expected: str) -> None:
    assert _statuses(_run(deployment, run=fake))["docker-daemon"] == expected


@pytest.mark.parametrize(
    ("fake", "expected"),
    [
        (FakeDocker(compose=None), "FAIL"),
        (FakeDocker(compose_rc=1, compose=""), "FAIL"),
        (FakeDocker(compose="1.29.2"), "FAIL"),
        (FakeDocker(compose="v2.29.7"), "PASS"),
        (FakeDocker(compose="5.8.1"), "PASS"),
    ],
)
def test_compose_plugin(deployment: dict[str, Path], fake: FakeDocker, expected: str) -> None:
    assert _statuses(_run(deployment, run=fake))["compose"] == expected


@pytest.mark.parametrize(
    ("arch", "expected"),
    [("x86_64", "PASS"), ("aarch64", "PASS"), ("s390x", "FAIL"), ("ppc64le", "FAIL")],
)
def test_host_architecture(deployment: dict[str, Path], arch: str, expected: str) -> None:
    fake = FakeDocker(info=f"29.1.0|/var/lib/docker|linux|{arch}")
    assert _statuses(_run(deployment, run=fake))["host-arch"] == expected


def test_only_read_only_docker_commands_run(deployment: dict[str, Path]) -> None:
    fake = FakeDocker()
    _run(deployment, run=fake, profiles=["prod"])
    allowed = {("docker", "info"), ("docker", "compose", "version")}
    for argv in fake.calls:
        assert tuple(argv[:2]) in allowed or tuple(argv[:3]) in allowed, argv
        # `docker compose config` prints resolved secrets; up/pull/start change state.
        assert not {"config", "up", "pull", "start", "run", "create", "login"} & set(argv)


# ── Compose file and env file ────────────────────────────────────────────────


def test_missing_compose_file_fails(deployment: dict[str, Path]) -> None:
    deployment["compose"].unlink()
    assert _statuses(_run(deployment))["compose-file"] == "FAIL"


def test_unrendered_bundle_template_fails() -> None:
    check, _model = cp.check_compose_file(RELEASE_TEMPLATE)
    assert check.status == "FAIL"
    assert "template" in check.detail


def test_missing_env_file_warns(deployment: dict[str, Path]) -> None:
    deployment["env"].unlink()
    results = _statuses(_run(deployment))
    assert results["env-file"] == "WARN"
    assert results["secret:NOVA_POSTGRES_PASSWORD"] == "FAIL"


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_group_or_world_accessible_env_file_fails(deployment: dict[str, Path], mode: int) -> None:
    deployment["env"].chmod(mode)
    check = _by_name(_run(deployment))["env-file"]
    assert check.status == "FAIL"
    assert f"{mode:04o}" in check.detail


def test_symlinked_env_file_fails(deployment: dict[str, Path]) -> None:
    real = deployment["root"] / "real.env"
    deployment["env"].rename(real)
    deployment["env"].symlink_to(real)
    assert _statuses(_run(deployment))["env-file"] == "FAIL"


def test_env_file_given_explicitly(deployment: dict[str, Path]) -> None:
    other = deployment["root"] / "elsewhere.env"
    other.write_text(f"NOVA_POSTGRES_PASSWORD={GOOD_SECRET}\n", encoding="utf-8")
    other.chmod(0o600)
    deployment["env"].unlink()
    results = _statuses(_run(deployment, env_file=other))
    assert results["env-file"] == "PASS"
    assert results["secret:NOVA_POSTGRES_PASSWORD"] == "PASS"


# ── Secrets ──────────────────────────────────────────────────────────────────

SECRET_CASES = [
    ("", "FAIL"),
    ("   ", "FAIL"),
    ("nova", "FAIL"),
    ("novapass", "FAIL"),
    ("changeme", "FAIL"),
    ("<generate-a-password>", "FAIL"),
    ("CHANGE_ME_please_0123456789", "FAIL"),
    ("short-but-real", "WARN"),
    ("p@ss/word:with#chars-and-long-enough", "WARN"),
    (GOOD_SECRET, "PASS"),
]


@pytest.mark.parametrize(("value", "expected"), SECRET_CASES)
def test_secret_values(deployment: dict[str, Path], value: str, expected: str) -> None:
    deployment["env"].write_text(f"NOVA_POSTGRES_PASSWORD={value}\n", encoding="utf-8")
    results = _run(deployment)
    assert _statuses(results)["secret:NOVA_POSTGRES_PASSWORD"] == expected


@pytest.mark.parametrize(("value", "_expected"), SECRET_CASES)
def test_a_secret_value_is_never_printed(
    deployment: dict[str, Path], value: str, _expected: str
) -> None:
    deployment["env"].write_text(f"NOVA_POSTGRES_PASSWORD={value}\n", encoding="utf-8")
    results = _run(deployment)
    rendered = cp.render(results) + json.dumps([vars(r) for r in results])
    if value.strip() and value not in {"nova"}:  # "nova" is also the service name
        assert value not in rendered


def test_unset_secret_fails_with_a_fix(deployment: dict[str, Path]) -> None:
    deployment["env"].write_text("# nothing here\n", encoding="utf-8")
    check = _by_name(_run(deployment))["secret:NOVA_POSTGRES_PASSWORD"]
    assert check.status == "FAIL"
    assert "not set" in check.detail
    assert check.fix


def test_the_shell_environment_overrides_the_env_file(deployment: dict[str, Path]) -> None:
    deployment["env"].write_text("NOVA_POSTGRES_PASSWORD=nova\n", encoding="utf-8")
    environ = {"HOME": str(deployment["root"]), "NOVA_POSTGRES_PASSWORD": GOOD_SECRET}
    check = _by_name(_run(deployment, environ=environ))["secret:NOVA_POSTGRES_PASSWORD"]
    assert check.status == "PASS"
    assert "shell environment" in check.detail


def test_source_tree_stack_names_the_bootstrap_script(tmp_path: Path) -> None:
    environ = {"HOME": str(tmp_path)}
    results = cp.run_preflight(
        SOURCE_COMPOSE,
        env_file=tmp_path / "absent.env",
        environ=environ,
        run=FakeDocker(),
        which=_which_docker,
        probe=_free_port_probe,
        free=_plenty,
        data_dir=tmp_path / "data",
    )
    secrets = {r.name: r for r in results if r.name.startswith("secret:")}
    assert set(secrets) == {
        "secret:NOVA_POSTGRES_PASSWORD",
        "secret:NOVA_CLICKHOUSE_PASSWORD",
        "secret:NOVA_AGE_PASSWORD",
        "secret:NOVA_NATS_PASSWORD",
    }
    for check in secrets.values():
        assert check.status == "FAIL"
        assert "compose_bootstrap.py" in check.fix


# ── .env syntax (docs.docker.com "Syntax for environment files"; compose-go dotenv) ──


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("K=val # comment", "val"),
        ("K=val# not a comment", "val# not a comment"),
        ("K=val\t# tab is not a space here", "val\t# tab is not a space here"),
        ('K="val # not a comment" # comment', "val # not a comment"),
        ("K='val # not a comment' # comment", "val # not a comment"),
        ('K="val"# comment', "val"),
        ("export K=val", "val"),
        ("  export   K = val  ", "val"),
        ("K: val", "val"),
        ("K=", ""),
        ('K=""', ""),
        ("K=val\r\n", "val"),
        ('K="a\\tb"', "a\tb"),
        ("K='a\\tb'", "a\\tb"),
        ("K=a\\tb", "a\\tb"),
        ('K="say \\"hi\\""', 'say "hi"'),
        ("K='it\\'s'", "it's"),
        ('K="back\\\\slash"', "back\\slash"),
        ('K="\\0123"', "S"),
        ('K="\\012"', "\\012"),
        ("K='multi\nline'", "multi\nline"),
        ("A=x\nK=${A}y", "xy"),
        ("A=x\nK=$A", "x"),
        ("K=${UNSET:-fallback}", "fallback"),
        ("K=${UNSET}", ""),
        ("A=x\nK='${A}'", "${A}"),
        ('A=x\nK="${A}"', "x"),
        ("K=$$literal", "$literal"),
        ("K=${UNSET:?boom}", None),
        ("K=${A:-${B}}", None),
    ],
)
def test_env_values_parse_like_compose(text: str, expected: str | None) -> None:
    values = cp.parse_env(text)
    assert "K" in values
    assert values["K"] == expected


@pytest.mark.parametrize(
    "text", ["# K=commented out", "K", "  K  ", "OTHER=1\n#K=2", "   # K=indented comment"]
)
def test_env_lines_that_set_nothing(text: str) -> None:
    assert "K" not in cp.parse_env(text)


def test_env_interpolation_reads_the_shell() -> None:
    assert cp.parse_env("K=${FROM_SHELL}x", {"FROM_SHELL": "s"}.get)["K"] == "sx"


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ('K="never closed', 1),
        ("A=1\nBAD KEY=2", 2),
        ("A=1\n\n# c\nK!=1", 4),
        ("=1", 1),
    ],
)
def test_env_syntax_errors_name_the_line(text: str, line: int) -> None:
    with pytest.raises(cp.EnvSyntaxError) as exc:
        cp.parse_env(text)
    assert exc.value.line == line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # The reviewer's case: an inline comment used to hide the demo value.
        ("NOVA_POSTGRES_PASSWORD=novapass # demo", "FAIL"),
        ("NOVA_POSTGRES_PASSWORD=nova # still the old demo value", "FAIL"),
        # ...and to inflate a short value past the length check.
        ("NOVA_POSTGRES_PASSWORD=shortpw # a long trailing comment here", "WARN"),
        (f"NOVA_POSTGRES_PASSWORD={GOOD_SECRET} # generated", "PASS"),
        (f"export NOVA_POSTGRES_PASSWORD='{GOOD_SECRET}'", "PASS"),
        (f'NOVA_POSTGRES_PASSWORD="{GOOD_SECRET}" # quoted', "PASS"),
        (f"NOVA_POSTGRES_PASSWORD: {GOOD_SECRET}", "PASS"),
    ],
)
def test_secret_check_reads_env_file_comments_like_compose(
    deployment: dict[str, Path], line: str, expected: str
) -> None:
    deployment["env"].write_text(line + "\n", encoding="utf-8")
    assert _statuses(_run(deployment))["secret:NOVA_POSTGRES_PASSWORD"] == expected


def test_unparseable_env_file_fails_without_echoing_it(deployment: dict[str, Path]) -> None:
    deployment["env"].write_text(
        'NOVA_POSTGRES_PASSWORD="hunter2-unterminated-secret\n', encoding="utf-8"
    )
    results = _run(deployment)
    check = _by_name(results)["env-file"]
    assert check.status == "FAIL"
    assert "line 1" in check.detail
    assert "hunter2" not in cp.render(results)


def test_secret_from_an_unresolvable_variable_warns(deployment: dict[str, Path]) -> None:
    deployment["env"].write_text("NOVA_POSTGRES_PASSWORD=${VAULT_PW:?unset}\n", encoding="utf-8")
    assert _statuses(_run(deployment))["secret:NOVA_POSTGRES_PASSWORD"] == "WARN"
    environ = {"HOME": str(deployment["root"]), "VAULT_PW": GOOD_SECRET}
    statuses = _statuses(_run(deployment, environ=environ))
    assert statuses["secret:NOVA_POSTGRES_PASSWORD"] == "PASS"


def test_unresolvable_data_dir_is_skipped(deployment: dict[str, Path]) -> None:
    deployment["env"].write_text(
        f"NOVA_POSTGRES_PASSWORD={GOOD_SECRET}\nNOVA_DATA_DIR=${{UNSET:?x}}\n", encoding="utf-8"
    )
    assert _statuses(_run(deployment, data_dir=None))["data-dir"] == "SKIP"


@pytest.mark.parametrize(
    ("value", "env", "expected"),
    [
        ("${A:+set}", {"A": "1"}, "set"),
        ("${A:+set}", {}, ""),
        ("${A+set}", {"A": ""}, "set"),
        ("${A-d}", {"A": ""}, ""),
        ("${A:-d}", {"A": ""}, "d"),
        ("${A?e}", {"A": ""}, ""),
        ("${A:?e}", {"A": ""}, None),
        ("$$A", {"A": "x"}, "$A"),
        ("p$A-q", {"A": "x"}, "px-q"),
    ],
)
def test_interpolate_forms(value: str, env: dict[str, str], expected: str | None) -> None:
    assert cp.interpolate(value, env.get) == expected


# ── Ports ────────────────────────────────────────────────────────────────────


def test_a_port_in_use_fails(deployment: dict[str, Path]) -> None:
    check = _by_name(_run(deployment, probe=lambda address, port: 0))["port:127.0.0.1:4321"]
    assert check.status == "FAIL"
    assert check.fix


def test_a_port_that_cannot_be_probed_warns(deployment: dict[str, Path]) -> None:
    results = _run(deployment, probe=lambda address, port: errno.EHOSTUNREACH)
    assert _statuses(results)["port:127.0.0.1:4321"] == "WARN"


def _compose_with_ports(deployment: dict[str, Path], *mappings: str) -> None:
    items = "\n".join(f'      - "{m}"' for m in mappings)
    deployment["compose"].write_text(
        f"services:\n  web:\n    image: x:1@{DIGEST}\n    ports:\n{items}\n", encoding="utf-8"
    )


def test_all_interfaces_binding_warns_and_probes_loopback(deployment: dict[str, Path]) -> None:
    _compose_with_ports(deployment, "0.0.0.0:8080:80", "9090:90", "[::]:7070:70")
    probed: list[tuple[str, int]] = []

    def probe(address: str, port: int) -> int:
        probed.append((address, port))
        return errno.ECONNREFUSED

    statuses = _statuses(_run(deployment, probe=probe))
    assert statuses["port:0.0.0.0:8080"] == "WARN"
    assert statuses["port:0.0.0.0:9090"] == "WARN"
    assert statuses["port:[::]:7070"] == "WARN"
    assert sorted(probed) == [("127.0.0.1", 8080), ("127.0.0.1", 9090), ("::1", 7070)]


def test_port_variables_resolve_and_unknown_forms_warn(deployment: dict[str, Path]) -> None:
    _compose_with_ports(
        deployment,
        "127.0.0.1:${WEB_PORT:-8443}:443",
        "127.0.0.1:${NOT_RESOLVABLE}:1",
        "127.0.0.1:5353:53/udp",
        "8000-8010:8000-8010",
        "4321",
    )
    results = _run(deployment)
    statuses = _statuses(results)
    assert statuses["port:127.0.0.1:8443"] == "PASS"
    assert statuses["port:127.0.0.1:5353"] == "SKIP"
    unchecked = [r for r in results if r.name == "port:web" and r.status == "WARN"]
    assert len(unchecked) == 2  # the unresolvable variable and the port range
    assert not [r for r in results if r.name.endswith(":4321")]  # container port only


def test_profiles_select_services(deployment: dict[str, Path]) -> None:
    statuses = _statuses(_run(deployment, profiles=["prod"]))
    assert statuses["port:127.0.0.1:4222"] == "PASS"
    assert statuses["image:extra"] == "WARN"  # tag-only


def test_compose_profiles_variable_is_honoured(deployment: dict[str, Path]) -> None:
    environ = {"HOME": str(deployment["root"]), "COMPOSE_PROFILES": "prod"}
    assert "image:extra" in _statuses(_run(deployment, environ=environ))


def test_connect_probe_sees_a_real_listener() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        assert cp._connect_probe("127.0.0.1", server.getsockname()[1]) == 0


# ── Images ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("image", "build", "expected"),
    [
        (f"postgres:16-alpine@{DIGEST}", False, "PASS"),
        ("postgres:16-alpine", False, "WARN"),
        ("postgres:latest", False, "WARN"),
        ("postgres", False, "WARN"),
        ("registry.local:5000/team/app", False, "WARN"),
        (None, True, "PASS"),
        (None, False, "WARN"),
    ],
)
def test_image_pinning(image: str | None, build: bool, expected: str) -> None:
    service = cp.Service(name="svc", image=image, build=build)
    assert cp.check_images([service])[0].status == expected


# ── Data directory and disk ──────────────────────────────────────────────────


def test_missing_data_dirs_fail(deployment: dict[str, Path]) -> None:
    check = _by_name(_run(deployment, data_dir=deployment["root"] / "nowhere"))["data-dir"]
    assert check.status == "FAIL"
    assert "chown -R 1000:1000" in check.fix


def test_data_dir_defaults_to_nova_data_dir_then_home(deployment: dict[str, Path]) -> None:
    root = deployment["root"]
    lookup_env = {"NOVA_DATA_DIR": str(root / "custom")}
    assert cp.resolve_data_dir(lookup_env.get, None) == root / "custom"
    assert cp.resolve_data_dir({"HOME": str(root)}.get, None) == root / "novafabric-data"
    assert cp.resolve_data_dir({}.get, None) is None
    assert cp.resolve_data_dir(lookup_env.get, root / "flag") == root / "flag"


def test_data_dir_from_env_file(deployment: dict[str, Path]) -> None:
    deployment["env"].write_text(
        f"NOVA_POSTGRES_PASSWORD={GOOD_SECRET}\nNOVA_DATA_DIR={deployment['data']}\n",
        encoding="utf-8",
    )
    results = _run(deployment, data_dir=None)
    assert _by_name(results)["data-dir"].status == "PASS"


def _st(mode: int, uid: int, gid: int) -> os.stat_result:
    return os.stat_result((stat.S_IFDIR | mode, 0, 0, 0, uid, gid, 0, 0, 0, 0))


@pytest.mark.parametrize(
    ("mode", "uid", "gid", "writable"),
    [
        (0o700, 1000, 1000, True),
        (0o750, 0, 1000, False),
        (0o770, 0, 1000, True),
        (0o755, 0, 0, False),
        (0o777, 0, 0, True),
        (0o500, 1000, 1000, False),
        # Only the matching class applies: owner bits for the owner, even when
        # group or other bits would allow the write (the kernel never falls
        # through to a later class).
        (0o557, 1000, 1000, False),
        (0o077, 1000, 1000, False),
        (0o507, 0, 1000, False),
        (0o570, 5, 1000, True),
        (0o003, 5, 5, True),
        (0o730, 1000, 0, True),
    ],
)
def test_writable_by_container_user(mode: int, uid: int, gid: int, writable: bool) -> None:
    assert cp._writable_by_container(_st(mode, uid, gid)) is writable


@pytest.mark.parametrize(
    ("free_bytes", "expected"),
    [(None, "SKIP"), (512 << 20, "FAIL"), (2 << 30, "WARN"), (50 << 30, "PASS")],
)
def test_disk_thresholds(tmp_path: Path, free_bytes: int | None, expected: str) -> None:
    check = cp.check_disk("data", tmp_path, 5 << 30, free=lambda path: free_bytes)
    assert check.status == expected


def test_docker_root_disk_is_checked(deployment: dict[str, Path]) -> None:
    fake = FakeDocker(info=f"29.1.0|{deployment['root']}|linux|x86_64")
    statuses = _statuses(_run(deployment, run=fake))
    assert statuses["disk:docker-root"] == "PASS"


# ── Read-only and robustness ─────────────────────────────────────────────────


def _snapshot(root: Path) -> dict[str, tuple[int, int, bytes]]:
    snap = {}
    for path in sorted(root.rglob("*")):
        info = os.lstat(path)
        content = path.read_bytes() if stat.S_ISREG(info.st_mode) else b""
        snap[str(path)] = (info.st_mode, info.st_mtime_ns, content)
    return snap


def test_the_preflight_changes_nothing_on_disk(deployment: dict[str, Path]) -> None:
    deployment["env"].chmod(0o644)  # a failing state it must report, not repair
    before = _snapshot(deployment["root"])
    _run(deployment, data_dir=deployment["root"] / "missing-data")
    assert _snapshot(deployment["root"]) == before
    assert not (deployment["root"] / "missing-data").exists()


def test_a_crashing_check_is_a_warning_not_a_traceback(
    deployment: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> list[object]:
        raise RuntimeError("secret-looking text must not leak")

    monkeypatch.setattr(cp, "check_images", boom)
    results = _run(deployment)
    check = _by_name(results)["images"]
    assert check.status == "WARN"
    assert "RuntimeError" in check.detail
    assert "secret-looking" not in cp.render(results)


def test_run_returns_none_for_a_missing_binary() -> None:
    assert cp._run(["nova-no-such-binary-for-preflight-test"]) is None


# ── Drift guards against the real compose files ──────────────────────────────


def test_parses_the_source_tree_compose_file() -> None:
    model = cp.parse_compose(SOURCE_COMPOSE.read_text(encoding="utf-8"))
    default = {s.name for s in cp.active_services(model, [])}
    assert default == {"postgres", "nova"}
    nova = next(s for s in model.services if s.name == "nova")
    assert nova.build and nova.ports == ["127.0.0.1:4321:${NOVA_PORT:-4321}"]
    prod = {s.name for s in cp.active_services(model, ["prod"])}
    assert {"clickhouse", "nats", "kafka", "pgbouncer", "janusgraph"} <= prod
    bootstrap = _load(
        "compose_bootstrap_for_preflight", REPO_ROOT / "scripts" / "compose_bootstrap.py"
    )
    assert set(model.required_vars) == set(bootstrap.REQUIRED_SECRETS)
    assert "NOVA_POSTGRES_PASSWORD" in model.dsn_vars


def test_parses_the_release_bundle_template() -> None:
    model = cp.parse_compose(RELEASE_TEMPLATE.read_text(encoding="utf-8"))
    assert [s.name for s in model.services] == ["postgres", "nova"]
    assert model.required_vars == ["NOVA_POSTGRES_PASSWORD"]
    assert model.template is True


@pytest.mark.parametrize("path", [SOURCE_COMPOSE, RELEASE_TEMPLATE])
def test_both_stacks_mount_the_data_dir_the_preflight_checks(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "${NOVA_DATA_DIR:-${HOME}/novafabric-data}/capsules:" in text
    assert "${NOVA_DATA_DIR:-${HOME}/novafabric-data}/nova:" in text


def test_container_uid_matches_the_dockerfile() -> None:
    dockerfile = (REPO_ROOT / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert f"useradd --uid {cp.CONTAINER_UID} --gid {cp.CONTAINER_GID}" in dockerfile


def test_script_has_a_python3_shebang() -> None:
    assert SCRIPT.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3\n")


# ── Backup readiness (--backup-dir) ──────────────────────────────────────────

NOW = 1_800_000_000.0
DAY = 86400.0


def _backups(root: Path, *files: tuple[str, float]) -> Path:
    """A backup directory holding *files*, each (name, age in days)."""
    backups = root / "backups"
    backups.mkdir()
    for name, age_days in files:
        path = backups / name
        path.write_bytes(b"x")
        os.utime(path, (NOW - age_days * DAY, NOW - age_days * DAY))
    return backups


def test_without_backup_dir_backup_readiness_is_skipped_with_a_hint(
    deployment: dict[str, Path],
) -> None:
    check = _by_name(_run(deployment))["backup"]
    assert check.status == "SKIP"  # type: ignore[attr-defined]
    assert "--backup-dir" in check.fix  # type: ignore[attr-defined]
    assert "disk:backup" not in _by_name(_run(deployment))


def test_a_recent_backup_passes_and_names_the_newest_file(deployment: dict[str, Path]) -> None:
    backups = _backups(deployment["root"], ("old.tar.gz", 20), ("pg-nightly.dump", 1.5))
    results = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))
    check = results["backup"]
    assert check.status == "PASS", check  # type: ignore[attr-defined]
    assert "pg-nightly.dump" in check.detail and "1.5 days" in check.detail  # type: ignore[attr-defined]
    assert results["disk:backup"].status == "PASS"  # type: ignore[attr-defined]


def test_an_old_newest_backup_warns(deployment: dict[str, Path]) -> None:
    backups = _backups(deployment["root"], ("novafabric-2026-01-01.tar.gz", 9))
    check = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))["backup"]
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "9.0 days old (over 7)" in check.detail  # type: ignore[attr-defined]


def test_the_age_threshold_is_configurable(deployment: dict[str, Path]) -> None:
    backups = _backups(deployment["root"], ("a.sql.gz", 9))
    run = _run(deployment, backup_dir=backups, max_backup_age_days=10, now=lambda: NOW)
    assert _by_name(run)["backup"].status == "PASS"  # type: ignore[attr-defined]


def test_an_empty_backup_dir_warns_rather_than_fails(deployment: dict[str, Path]) -> None:
    # A first install has no backup yet; that is worth saying, not worth blocking.
    backups = _backups(deployment["root"], ("notes.txt", 0), ("half.tar", 0))
    check = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))["backup"]
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "no backup file yet" in check.detail  # type: ignore[attr-defined]


def test_a_symlinked_or_directory_backup_entry_is_not_counted(deployment: dict[str, Path]) -> None:
    backups = _backups(deployment["root"], ("real.tar.gz", 30))
    (backups / "dir.tar.gz").mkdir()
    os.utime(backups / "dir.tar.gz", (NOW, NOW))  # newest of all: would win if counted
    (backups / "link.dump").symlink_to(backups / "real.tar.gz")
    os.utime(backups / "link.dump", (NOW, NOW), follow_symlinks=False)
    check = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))["backup"]
    assert "real.tar.gz" in check.detail  # type: ignore[attr-defined]
    assert check.status == "WARN"  # type: ignore[attr-defined]


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_a_named_backup_dir_that_is_not_a_directory_fails(
    deployment: dict[str, Path], kind: str
) -> None:
    target = deployment["root"] / "backups"
    if kind == "file":
        target.write_text("not a dir", encoding="utf-8")
    results = _by_name(_run(deployment, backup_dir=target, now=lambda: NOW))
    assert results["backup"].status == "FAIL"  # type: ignore[attr-defined]
    assert "disk:backup" not in results
    assert not (target.is_dir())  # reported, never created


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a mode-0555 directory")
def test_an_unwritable_backup_dir_warns_even_with_a_fresh_backup(
    deployment: dict[str, Path],
) -> None:
    backups = _backups(deployment["root"], ("fresh.tar.gz", 0.1))
    backups.chmod(0o555)
    try:
        check = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))["backup"]
    finally:
        backups.chmod(0o755)
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "cannot write it" in check.detail  # type: ignore[attr-defined]


def test_the_backup_check_changes_nothing_on_disk(deployment: dict[str, Path]) -> None:
    backups = _backups(deployment["root"], ("a.tar.gz", 3))
    before = _snapshot(deployment["root"])
    _run(deployment, backup_dir=backups, now=lambda: NOW)
    _run(deployment, backup_dir=deployment["root"] / "nope", now=lambda: NOW)
    assert _snapshot(deployment["root"]) == before
    assert not (deployment["root"] / "nope").exists()


def test_the_cli_takes_backup_dir_and_age(
    deployment: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: dict[str, object] = {}

    def fake_run(*args: object, **kwargs: object) -> list[object]:
        seen.update(kwargs)
        return [cp.Check("backup", "PASS", "ok")]

    monkeypatch.setattr(cp, "run_preflight", fake_run)
    argv = ["--backup-dir", "/srv/b", "--max-backup-age-days", "2", "--json"]
    assert cp.main(argv) == 0
    assert seen["backup_dir"] == Path("/srv/b") and seen["max_backup_age_days"] == 2.0
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cp.main(["--max-backup-age-days", "-1"])


def test_an_empty_backup_file_is_not_a_backup(deployment: dict[str, Path]) -> None:
    backups = _backups(deployment["root"], ("good.tar.gz", 30))
    (backups / "failed.dump").write_bytes(b"")
    os.utime(backups / "failed.dump", (NOW, NOW))
    check = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))["backup"]
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "good.tar.gz" in check.detail  # type: ignore[attr-defined]
    assert "1 empty file(s) ignored" in check.detail  # type: ignore[attr-defined]


def test_a_backup_dated_in_the_future_cannot_hide_a_stale_one(
    deployment: dict[str, Path],
) -> None:
    backups = _backups(deployment["root"], ("stale.tar.gz", 400), ("skewed.tar.gz", -30))
    check = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))["backup"]
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "in the future" in check.detail  # type: ignore[attr-defined]


def test_a_hostile_backup_file_name_is_escaped_not_printed_raw(
    deployment: dict[str, Path],
) -> None:
    backups = _backups(deployment["root"])
    names = [b"\xff.tar.gz", b"a\n PASS  fake\x1b[31m.tar.gz"]
    for raw in names:
        path = os.path.join(os.fsencode(backups), raw)
        with open(path, "wb") as fh:
            fh.write(b"x")
        os.utime(path, (NOW - DAY, NOW - DAY))
    results = _run(deployment, backup_dir=backups, now=lambda: NOW)
    text = cp.render(results)  # type: ignore[arg-type]
    text.encode("utf-8")  # no lone surrogate reaches the output
    detail = _by_name(results)["backup"].detail  # type: ignore[attr-defined]
    assert "\n" not in detail and "\x1b" not in detail
    assert detail.isprintable()


def test_a_non_utf8_backup_dir_prints_without_a_traceback(
    deployment: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    raw = os.path.join(os.fsencode(deployment["root"]), b"\xffbackups")
    os.mkdir(raw)
    backup_dir = Path(os.fsdecode(raw))
    text = cp.render(_run(deployment, backup_dir=backup_dir, now=lambda: NOW))  # type: ignore[arg-type]
    assert "\\udcff" in text
    text.encode("utf-8")


def test_the_empty_file_note_also_shows_on_pass(deployment: dict[str, Path]) -> None:
    backups = _backups(deployment["root"], ("ok.tar.gz", 0.5))
    (backups / "z.dump").write_bytes(b"")
    check = _by_name(_run(deployment, backup_dir=backups, now=lambda: NOW))["backup"]
    assert check.status == "PASS"  # type: ignore[attr-defined]
    assert "1 empty file(s) ignored" in check.detail  # type: ignore[attr-defined]


# ── auth-tls: the deployment's authentication and TLS posture (#232) ─────────


def _compose_nova(
    deployment: dict[str, Path],
    environment: str = "",
    ports: str = '      - "127.0.0.1:4321:4321"\n',
    extra: str = "",
) -> None:
    deployment["compose"].write_text(
        "services:\n"
        "  nova:\n"
        f"    image: ghcr.io/mskazemi/novafabric:0.110.0@{DIGEST}\n"
        + (f"    ports:\n{ports}" if ports else "")
        + (f"    environment:\n{environment}" if environment else "")
        + extra,
        encoding="utf-8",
    )


def _auth_tls(results: list[object]) -> list[object]:
    return [r for r in results if r.name.startswith("auth-tls:")]  # type: ignore[attr-defined]


def _only_auth_tls(results: list[object]) -> object:
    found = _auth_tls(results)
    assert len(found) == 1, found
    return found[0]


@pytest.mark.parametrize("path", [SOURCE_COMPOSE, RELEASE_TEMPLATE])
def test_both_shipped_stacks_pass_auth_tls(path: Path, deployment: dict[str, Path]) -> None:
    text = path.read_text(encoding="utf-8").replace("@VERSION@", "0.110.0")
    deployment["compose"].write_text(text, encoding="utf-8")
    check = _only_auth_tls(_run(deployment))
    assert (check.name, check.status) == ("auth-tls:nova", "PASS")  # type: ignore[attr-defined]
    assert "dashboard mode" in check.detail and "loopback only" in check.detail  # type: ignore[attr-defined]
    assert "plain HTTP" in check.detail  # type: ignore[attr-defined]


def test_only_novafabric_services_are_checked(deployment: dict[str, Path]) -> None:
    results = _run(deployment)  # BUNDLE_COMPOSE: postgres + nova (+ a prod-only nats)
    assert [r.name for r in _auth_tls(results)] == ["auth-tls:nova"]  # type: ignore[attr-defined]


def test_a_built_service_with_novafabric_settings_is_checked(deployment: dict[str, Path]) -> None:
    deployment["compose"].write_text(
        "services:\n  app:\n    build:\n      context: .\n    ports:\n"
        '      - "127.0.0.1:4321:4321"\n    environment:\n      NOVAFABRIC_HOME: /data/nova\n',
        encoding="utf-8",
    )
    assert _only_auth_tls(_run(deployment)).status == "PASS"  # type: ignore[attr-defined]


def test_plain_http_on_every_interface_warns(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, ports='      - "4321:4321"\n')
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "clear text" in check.detail  # type: ignore[attr-defined]
    assert "SSH tunnel" in check.fix and "TLS" in check.fix  # type: ignore[attr-defined]


def test_dashboard_tls_on_every_interface_passes(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment="      NOVA_TLS_CERT_PATH: /certs/tls.crt\n      NOVA_TLS_KEY_PATH: /certs/tls.key\n",
        ports='      - "0.0.0.0:4321:4321"\n',
    )
    check = _only_auth_tls(_run(deployment))
    assert check.status == "PASS"  # type: ignore[attr-defined]
    assert "TLS" in check.detail and "not checked here" in check.detail  # type: ignore[attr-defined]


@pytest.mark.parametrize("present", ["NOVA_TLS_CERT_PATH", "NOVA_TLS_KEY_PATH"])
def test_dashboard_half_configured_tls_fails(deployment: dict[str, Path], present: str) -> None:
    _compose_nova(deployment, environment=f"      {present}: /certs/x\n")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "FAIL"  # type: ignore[attr-defined]
    assert "NOVA_TLS_CERT_PATH" in check.detail and "NOVA_TLS_KEY_PATH" in check.detail  # type: ignore[attr-defined]


def test_server_mode_with_auth_on_passes(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, environment="      NOVA_MODE: server\n")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "PASS"  # type: ignore[attr-defined]
    assert "server mode" in check.detail  # type: ignore[attr-defined]


@pytest.mark.parametrize("truthy", ["1", "true", "YES", "on", '"1"'])
def test_server_mode_without_auth_and_without_the_public_ack_fails(
    deployment: dict[str, Path], truthy: str
) -> None:
    _compose_nova(
        deployment,
        environment=f"      NOVA_MODE: server\n      NOVAFABRIC_SERVER_INSECURE_NO_AUTH: {truthy}\n",
    )
    check = _only_auth_tls(_run(deployment))
    assert check.status == "FAIL"  # type: ignore[attr-defined]
    assert "refuses to start" in check.detail  # type: ignore[attr-defined]
    assert "NOVAFABRIC_SERVER_INSECURE_NO_AUTH" in check.fix  # type: ignore[attr-defined]


def test_server_mode_without_auth_beyond_loopback_fails(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment=(
            "      NOVA_MODE: server\n      NOVAFABRIC_SERVER_INSECURE_NO_AUTH: 1\n"
            "      NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC: 1\n"
        ),
        ports='      - "0.0.0.0:7433:7433"\n',
    )
    fails = [c for c in _auth_tls(_run(deployment)) if c.status == "FAIL"]  # type: ignore[attr-defined]
    assert len(fails) == 1 and "beyond loopback" in fails[0].detail  # type: ignore[attr-defined]


def test_server_mode_without_auth_on_loopback_warns(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment=(
            "      - NOVA_MODE=server\n      - NOVAFABRIC_SERVER_INSECURE_NO_AUTH=true\n"
            "      - NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC=true\n"
        ),
    )
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "local user" in check.detail  # type: ignore[attr-defined]


def test_server_mode_tls_enabled_without_both_paths_fails(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment="      NOVA_MODE: server\n      NOVA_TLS_ENABLED: 'true'\n      NOVA_TLS_CERT_PATH: /c\n",
    )
    check = _only_auth_tls(_run(deployment))
    assert check.status == "FAIL"  # type: ignore[attr-defined]
    assert "NOVA_TLS_ENABLED" in check.detail  # type: ignore[attr-defined]


def test_server_mode_tls_paths_without_enabled_warn(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment="      NOVA_MODE: server\n      NOVA_TLS_CERT_PATH: /c\n      NOVA_TLS_KEY_PATH: /k\n",
    )
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "ignored" in check.detail and "NOVA_TLS_ENABLED" in check.detail  # type: ignore[attr-defined]


def test_server_auth_settings_in_dashboard_mode_warn(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, environment="      NOVAFABRIC_SERVER_INSECURE_NO_AUTH: 1\n")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "no effect in dashboard mode" in check.detail  # type: ignore[attr-defined]


def test_falsy_values_count_as_unset(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment=(
            "      NOVA_MODE: server\n      NOVAFABRIC_SERVER_INSECURE_NO_AUTH: '0'\n"
            '      NOVA_TLS_ENABLED: ""\n'
        ),
    )
    assert _only_auth_tls(_run(deployment)).status == "PASS"  # type: ignore[attr-defined]


def test_an_unknown_mode_fails(deployment: dict[str, Path]) -> None:
    # A81: the entrypoint exits 2 on an unknown NOVA_MODE, so this is a FAIL.
    _compose_nova(deployment, environment="      NOVA_MODE: kiosk\n")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "FAIL"  # type: ignore[attr-defined]
    assert "unknown NOVA_MODE" in check.detail  # type: ignore[attr-defined]
    assert "kiosk" not in cp.render(_run(deployment))  # a value is never printed


@pytest.mark.parametrize(
    "line",
    [
        "      NOVA_MODE: Server\n",  # case: the entrypoint compares as is
        "      NOVA_MODE: SERVER\n",
        '      NOVA_MODE: "server "\n',  # a quoted trailing space reaches the container
        "      NOVA_MODE: ' dashboard'\n",
        "      - NOVA_MODE=sever\n",
    ],
)
def test_a_mode_the_entrypoint_refuses_fails_without_trimming(
    deployment: dict[str, Path], line: str
) -> None:
    # It used to strip the value and only warn; the image exits 2 on each of these.
    _compose_nova(deployment, environment=line)
    check = _only_auth_tls(_run(deployment))
    assert check.status == "FAIL", check  # type: ignore[attr-defined]
    assert "unknown NOVA_MODE" in check.detail  # type: ignore[attr-defined]
    assert "'dashboard' or 'server' (unset means dashboard)" in check.detail  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "environment",
    [
        "",  # unset: the entrypoint's default
        '      NOVA_MODE: ""\n',  # empty: ${NOVA_MODE:-dashboard} means dashboard too
        "      NOVA_MODE: dashboard\n",
        "      NOVA_MODE:   dashboard   # plain YAML scalars carry no surrounding spaces\n",
    ],
)
def test_unset_empty_and_exact_dashboard_are_dashboard(
    deployment: dict[str, Path], environment: str
) -> None:
    _compose_nova(deployment, environment=environment)
    check = _only_auth_tls(_run(deployment))
    assert check.status == "PASS", check  # type: ignore[attr-defined]
    assert "unknown NOVA_MODE" not in check.detail  # type: ignore[attr-defined]


def test_an_unknown_mode_from_the_env_file_fails(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, environment="      - NOVA_MODE=${NOVA_MODE:-dashboard}\n")
    env = deployment["env"]
    env.write_text(f"NOVA_POSTGRES_PASSWORD={GOOD_SECRET}\nNOVA_MODE=Server\n", encoding="utf-8")
    env.chmod(0o600)
    check = _only_auth_tls(_run(deployment))
    assert check.status == "FAIL"  # type: ignore[attr-defined]
    assert "unknown NOVA_MODE" in check.detail  # type: ignore[attr-defined]


def test_settings_resolve_from_env_file_shell_and_pass_through(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment=(
            "      - NOVA_MODE=${NOVA_MODE:-dashboard}\n"
            "      - NOVAFABRIC_SERVER_INSECURE_NO_AUTH\n"  # pass-through from the shell
        ),
    )
    env = deployment["env"]
    env.write_text(f"NOVA_POSTGRES_PASSWORD={GOOD_SECRET}\nNOVA_MODE=server\n", encoding="utf-8")
    env.chmod(0o600)
    environ = {"HOME": str(deployment["root"]), "NOVAFABRIC_SERVER_INSECURE_NO_AUTH": "1"}
    check = _only_auth_tls(_run(deployment, environ=environ))
    assert check.status == "FAIL"  # type: ignore[attr-defined]
    assert "refuses to start" in check.detail  # type: ignore[attr-defined]


def test_an_unresolvable_setting_warns_not_guesses(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, environment="      NOVA_MODE: ${NOVA_MODE:?set it}\n")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "NOVA_MODE" in check.detail and "cannot resolve" in check.detail  # type: ignore[attr-defined]


def test_an_unresolvable_port_leaves_exposure_unchecked(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, ports='      - "${BIND_IP:?}:4321:4321"\n')
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "exposure" in check.detail  # type: ignore[attr-defined]


def test_no_published_port_passes(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, ports="")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "PASS"  # type: ignore[attr-defined]
    assert "no host port" in check.detail  # type: ignore[attr-defined]


def test_an_env_file_is_named_as_not_read(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, extra="    env_file: nova.env\n")
    statuses = {c.status for c in _auth_tls(_run(deployment))}  # type: ignore[attr-defined]
    assert statuses == {"WARN"}
    assert any("env_file" in c.detail for c in _auth_tls(_run(deployment)))  # type: ignore[attr-defined]


def test_auth_tls_never_prints_a_setting_value(deployment: dict[str, Path]) -> None:
    marker = "/very/private/cert-path-0123"
    _compose_nova(
        deployment,
        environment=f"      NOVA_TLS_CERT_PATH: {marker}\n      NOVA_TLS_KEY_PATH: {marker}.key\n",
        ports='      - "0.0.0.0:4321:4321"\n',
    )
    rendered = cp.render(_run(deployment))
    assert marker not in rendered


def test_an_inline_comment_is_not_part_of_the_value(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, environment="      NOVA_MODE: server  # the REST API\n")
    check = _only_auth_tls(_run(deployment))
    assert (check.status, "server mode" in check.detail) == ("PASS", True)  # type: ignore[attr-defined]


def test_parses_environment_in_both_forms() -> None:
    model = cp.parse_compose(
        "services:\n  a:\n    environment:\n      K1: v1\n      K2: 'v 2'\n"
        "  b:\n    environment:\n      - K3=v3\n      - K4\n    ports:\n      - '1:1'\n"
    )
    a, b = model.services
    assert a.environment == [("K1", "v1"), ("K2", "v 2")]
    assert b.environment == [("K3", "v3"), ("K4", None)]
    assert b.ports == ["1:1"]


# -- forms the parser must read, or say it did not (independent review) ----


def test_environment_items_at_the_key_indent_are_read(deployment: dict[str, Path]) -> None:
    """A block sequence at its key's own indent is valid YAML."""
    deployment["compose"].write_text(
        "services:\n  nova:\n"
        f"    image: ghcr.io/mskazemi/novafabric:0.110.0@{DIGEST}\n"
        "    environment:\n    - NOVA_MODE=server\n"
        "    - NOVAFABRIC_SERVER_INSECURE_NO_AUTH=1\n"
        "    - NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC=1\n"
        '    ports:\n    - "7433:7433"\n',
        encoding="utf-8",
    )
    nova = cp.parse_compose(deployment["compose"].read_text(encoding="utf-8")).services[0]
    assert nova.ports == ["7433:7433"]
    assert [k for k, _ in nova.environment] == [
        "NOVA_MODE",
        "NOVAFABRIC_SERVER_INSECURE_NO_AUTH",
        "NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC",
    ]
    fails = [c for c in _auth_tls(_run(deployment)) if c.status == "FAIL"]  # type: ignore[attr-defined]
    assert len(fails) == 1 and "beyond loopback" in fails[0].detail  # type: ignore[attr-defined]


def test_a_key_without_a_value_passes_through_from_the_shell(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment="      NOVA_MODE: server\n      NOVAFABRIC_SERVER_INSECURE_NO_AUTH:\n",
    )
    environ = {"HOME": str(deployment["root"]), "NOVAFABRIC_SERVER_INSECURE_NO_AUTH": "1"}
    check = _only_auth_tls(_run(deployment, environ=environ))
    assert check.status == "FAIL" and "refuses to start" in check.detail  # type: ignore[attr-defined]
    assert _only_auth_tls(_run(deployment)).status == "PASS"  # type: ignore[attr-defined]


def test_quoted_keys_are_read(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment='      "NOVA_MODE": server\n      \'NOVAFABRIC_SERVER_INSECURE_NO_AUTH\': "1"\n',
    )
    check = _only_auth_tls(_run(deployment))
    assert check.status == "FAIL" and "refuses to start" in check.detail  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "line",
    [
        "      <<: *common\n",
        "      NOVA_TLS_CERT_PATH: >-\n        /certs/tls.crt\n",
        "      NOVA_MODE: *mode\n",
        "      - 'not a name'\n",
    ],
    ids=["merge-key", "block-scalar", "alias", "bad-item"],
)
def test_an_environment_form_it_cannot_read_warns_not_guesses(
    deployment: dict[str, Path], line: str
) -> None:
    _compose_nova(deployment, environment=line)
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN"  # type: ignore[attr-defined]
    assert "does not read" in check.detail  # type: ignore[attr-defined]


def test_host_networking_counts_as_published_beyond_loopback(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, ports="", extra="    network_mode: host\n")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN" and "clear text" in check.detail  # type: ignore[attr-defined]
    _compose_nova(
        deployment,
        ports="",
        environment=(
            "      NOVA_MODE: server\n      NOVAFABRIC_SERVER_INSECURE_NO_AUTH: 1\n"
            "      NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC: 1\n"
        ),
        extra='    network_mode: "host"\n',
    )
    fails = [c for c in _auth_tls(_run(deployment)) if c.status == "FAIL"]  # type: ignore[attr-defined]
    assert len(fails) == 1 and "beyond loopback" in fails[0].detail  # type: ignore[attr-defined]


def test_a_shared_network_leaves_exposure_unchecked(deployment: dict[str, Path]) -> None:
    _compose_nova(deployment, ports="", extra="    network_mode: service:proxy\n")
    check = _only_auth_tls(_run(deployment))
    assert check.status == "WARN" and "exposure" in check.detail  # type: ignore[attr-defined]


def test_no_auth_with_unresolvable_exposure_warns_not_fails(deployment: dict[str, Path]) -> None:
    _compose_nova(
        deployment,
        environment=(
            "      NOVA_MODE: server\n      NOVAFABRIC_SERVER_INSECURE_NO_AUTH: 1\n"
            "      NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC: 1\n"
        ),
        ports='      - "${BIND_IP:?}:7433:7433"\n',
    )
    statuses = {c.status for c in _auth_tls(_run(deployment))}  # type: ignore[attr-defined]
    assert statuses == {"WARN"}


def test_a_padded_boolean_is_read_as_the_server_reads_it(deployment: dict[str, Path]) -> None:
    """server/config.py lower-cases without stripping: ' true' is off."""
    _compose_nova(
        deployment,
        environment="      NOVA_MODE: server\n      NOVAFABRIC_SERVER_INSECURE_NO_AUTH: ' true'\n",
    )
    assert _only_auth_tls(_run(deployment)).status == "PASS"  # type: ignore[attr-defined]
