"""Container hardening of the Compose stacks (#231).

Both the source-tree stack (deploy/docker/docker-compose.yml) and the release
bundle template (deploy/docker/release/compose.yaml) must keep:

* PostgreSQL on an internal network only, with no published port;
* PostgreSQL and the `nova` service on a read-only root filesystem, with every
  capability dropped (PostgreSQL adds back only what its entrypoint needs) and
  no privilege escalation.

They were checked live against the published image with
scripts/compose_bundle_smoke.py; these tests keep the files from drifting.

The source tree's optional services (the ``prod`` and ``age`` profiles) drop
every capability and cannot escalate. Each runs read-only except Kafka, and
adds back only what its entrypoint needs. These tests read the files; the
running containers are checked by ``scripts/compose_services_smoke.py``
(``compose-services.yml``), which starts the services and reads ``docker
inspect``.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"
RELEASE = REPO_ROOT / "deploy" / "docker" / "release" / "compose.yaml"
#: What the postgres entrypoint needs to chown the data directory and drop to
#: the postgres user; nothing else may be added back.
POSTGRES_CAPS = {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"}


def _load(path: Path) -> dict[str, Any]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


@pytest.fixture(params=[SOURCE, RELEASE], ids=["source-tree", "release-bundle"])
def stack(request: pytest.FixtureRequest) -> dict[str, Any]:
    return _load(request.param)


def _hardened(service: dict[str, Any]) -> None:
    assert service.get("read_only") is True
    assert service.get("cap_drop") == ["ALL"]
    assert "no-new-privileges:true" in service.get("security_opt", [])


def test_postgres_is_on_an_internal_network_only(stack: dict[str, Any]) -> None:
    pg = stack["services"]["postgres"]
    assert pg.get("networks") == ["backend"]
    assert "ports" not in pg
    assert stack["networks"]["backend"].get("internal") is True


def test_postgres_runs_read_only_with_only_the_capabilities_it_needs(
    stack: dict[str, Any],
) -> None:
    pg = stack["services"]["postgres"]
    _hardened(pg)
    assert set(pg.get("cap_add", [])) == POSTGRES_CAPS
    tmpfs = " ".join(pg.get("tmpfs", []))
    assert "/var/run/postgresql" in tmpfs and "/tmp" in tmpfs


def test_nova_runs_read_only_with_no_capabilities(stack: dict[str, Any]) -> None:
    nova = stack["services"]["nova"]
    _hardened(nova)
    assert "cap_add" not in nova
    assert any(t.startswith("/tmp") for t in nova.get("tmpfs", []))
    assert "backend" in nova.get("networks", [])
    targets = {v.rsplit(":", 1)[-1] for v in nova["volumes"]}
    assert {"/data/capsules", "/data/nova", "/data/kuzu"} <= targets


#: Writes that default to HOME or the working directory (both read-only, and HOME is
#: not even created by the image) unless pointed at the data volume.
WRITE_PATH_ENV = (
    "NOVAFABRIC_AUDIT_LOG_PATH",
    "NOVAFABRIC_KEYRING_DIR",
    "NOVAFABRIC_VIEWS_DIR",
    "TMPDIR",
)


@pytest.mark.parametrize("var", WRITE_PATH_ENV)
def test_nova_writes_outside_its_volumes_go_to_the_data_volume(
    stack: dict[str, Any], var: str
) -> None:
    env = stack["services"]["nova"]["environment"]
    assert str(env.get(var, "")).startswith("/data/nova/"), f"{var} is not under /data/nova"


def test_the_entrypoint_creates_the_tmpdir() -> None:
    entrypoint = (REPO_ROOT / "deploy" / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    tmpdir = _load(RELEASE)["services"]["nova"]["environment"]["TMPDIR"]
    assert f"mkdir -p {tmpdir}" in entrypoint


def test_only_the_loopback_dashboard_is_published_in_the_bundle() -> None:
    services = _load(RELEASE)["services"]
    published = {name: s.get("ports") for name, s in services.items() if s.get("ports")}
    assert published == {"nova": ["127.0.0.1:4321:4321"]}


def test_pgbouncer_requires_a_password_and_listens_where_it_is_checked() -> None:
    pgb = _load(SOURCE)["services"]["pgbouncer"]
    env = pgb["environment"]
    assert env["AUTH_TYPE"] == "scram-sha-256", "trust lets any local client in"
    port = env["LISTEN_PORT"]
    assert pgb["ports"] == [f"127.0.0.1:{port}:{port}"]
    assert f"-p {port}" in " ".join(pgb["healthcheck"]["test"])
    assert "backend" in pgb["networks"]


#: Reference files next to the stack that describe the compose PgBouncer service.
PGBOUNCER_REFERENCES = ("pgbouncer.ini", "pgbouncer-userlist.txt", "README-pgbouncer.md")


@pytest.mark.parametrize("name", PGBOUNCER_REFERENCES)
def test_no_reference_file_says_the_compose_pgbouncer_trusts_clients(name: str) -> None:
    """Two of these still said ``AUTH_TYPE=trust`` after the service moved to SCRAM:
    an operator reading them would think the published port lets anyone in, or that
    trust is the intended setting."""
    text = (REPO_ROOT / "deploy" / "docker" / name).read_text(encoding="utf-8")
    assert re.search(r"AUTH_TYPE\s*[=:]\s*trust", text) is None, name
    assert _load(SOURCE)["services"]["pgbouncer"]["environment"]["AUTH_TYPE"] in text, name


def test_nothing_else_joins_the_postgres_network() -> None:
    services = _load(SOURCE)["services"]
    on_backend = {n for n, s in services.items() if "backend" in (s.get("networks") or [])}
    assert on_backend == {"postgres", "nova", "pgbouncer"}


#: Optional service -> the capabilities its entrypoint needs added back. ClickHouse's
#: entrypoint also stops its own init server, which runs as another user (KILL).
OPTIONAL_CAPS: dict[str, set[str]] = {
    "clickhouse": POSTGRES_CAPS | {"KILL"},
    "nats": set(),
    "kafka": set(),
    "pgbouncer": set(),
    "janusgraph": set(),
    "age": POSTGRES_CAPS,
}
#: Kafka writes its final config next to files the image ships in /opt/kafka/config.
WRITABLE_ROOT = {"kafka"}


def test_every_source_service_is_covered_here() -> None:
    services = set(_load(SOURCE)["services"])
    assert services == {"postgres", "nova"} | set(OPTIONAL_CAPS)


@pytest.mark.parametrize("name", sorted(OPTIONAL_CAPS))
def test_optional_services_drop_every_capability_they_do_not_need(name: str) -> None:
    svc = _load(SOURCE)["services"][name]
    assert svc.get("cap_drop") == ["ALL"]
    assert set(svc.get("cap_add", [])) == OPTIONAL_CAPS[name]
    assert "no-new-privileges:true" in svc.get("security_opt", [])
    assert bool(svc.get("read_only")) is (name not in WRITABLE_ROOT)
    assert "privileged" not in svc


@pytest.mark.parametrize(
    ("name", "path", "uid"),
    [("pgbouncer", "/etc/pgbouncer", 70), ("janusgraph", "/etc/opt/janusgraph", 999)],
)
def test_a_non_root_entrypoint_owns_the_tmpfs_it_writes_its_config_to(
    name: str, path: str, uid: int
) -> None:
    mounts = _load(SOURCE)["services"][name]["tmpfs"]
    mount = next(m for m in mounts if m.split(":", 1)[0] == path)
    assert f"uid={uid}" in mount and f"gid={uid}" in mount


def test_every_published_source_port_is_on_loopback() -> None:
    for name, svc in _load(SOURCE)["services"].items():
        for port in svc.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), (name, port)


def _kraft_compose_files() -> list[Path]:
    """Every tracked Compose file that runs a KRaft Kafka (a controller listener)."""
    import subprocess

    tracked = subprocess.run(
        ["git", "ls-files", "*compose*.yml", "*compose*.yaml"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [REPO_ROOT / f for f in tracked if "CONTROLLER://" in (REPO_ROOT / f).read_text()]


def test_kafka_listener_guard_covers_more_than_the_main_compose_file() -> None:
    files = _kraft_compose_files()
    assert SOURCE in files
    assert REPO_ROOT / "deploy" / "hpc" / "test-cluster" / "docker-compose.yml" in files


@pytest.mark.parametrize(
    "path", _kraft_compose_files(), ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_kafka_listens_without_the_meta_address_it_refuses_to_advertise(path: Path) -> None:
    # Kafka 3.9 refuses to start when the controller registers as 0.0.0.0, which an
    # explicit 0.0.0.0 listener host does; a blank host binds every interface instead.
    for svc in _load(path)["services"].values():
        listeners = (svc.get("environment") or {}).get("KAFKA_LISTENERS", "")
        assert "0.0.0.0" not in listeners, (path.name, listeners)


def test_kafka_serves_the_network_and_the_host_each_an_address_it_can_reach() -> None:
    kafka = _load(SOURCE)["services"]["kafka"]
    env = kafka["environment"]
    advertised = dict(item.split("://", 1) for item in env["KAFKA_ADVERTISED_LISTENERS"].split(","))
    # containers resolve the service name; a host client only reaches loopback
    assert advertised == {"PLAINTEXT": "kafka:9092", "HOST": "localhost:9092"}
    assert "HOST://:29092" in env["KAFKA_LISTENERS"].split(",")
    assert kafka["ports"] == ["127.0.0.1:9092:29092"]


#: Directories an image ships files in that its service needs: a tmpfs would hide
#: them (ClickHouse's config.d holds its listen_host; over a tmpfs it bound
#: localhost only and refused every other container).
IMAGE_CONFIG_DIRS = {
    "clickhouse": "/etc/clickhouse-server/config.d",
    "kafka": "/opt/kafka/config",
}


@pytest.mark.parametrize(("name", "path"), sorted(IMAGE_CONFIG_DIRS.items()))
def test_no_tmpfs_hides_a_directory_the_image_ships_config_in(name: str, path: str) -> None:
    mounts = _load(SOURCE)["services"][name].get("tmpfs", [])
    assert path not in {m.split(":", 1)[0] for m in mounts}


def test_clickhouse_logs_to_the_console_with_a_size_cap() -> None:
    ch = _load(SOURCE)["services"]["clickhouse"]
    assert ch["logging"] == {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}
    # no log directory on tmpfs: it filled at trace level and was lost on restart
    assert not any("/var/log" in m for m in ch.get("tmpfs", []))
    # the setting is written at start into conf.d (an empty tmpfs ClickHouse merges),
    # not bind-mounted: a bind mount keeps the host file's mode, and the server user
    # could not read a 0600 checkout
    assert not any("clickhouse" in str(v) and ".xml" in str(v) for v in ch["volumes"])
    assert "/etc/clickhouse-server/conf.d" in {m.split(":", 1)[0] for m in ch["tmpfs"]}
    shell, flag, script, arg0 = ch["entrypoint"]
    assert (shell, flag, arg0) == ("sh", "-c", "sh")
    # arguments reach the image's entrypoint (`docker compose run clickhouse bash`)
    assert script.endswith('&& exec /entrypoint.sh "$$@"')
    written = re.search(r"'(<clickhouse>.*</clickhouse>)'", script)
    assert written is not None
    assert "> /etc/clickhouse-server/conf.d/novafabric-logging.xml" in script
    logger = ET.fromstring(written.group(1)).find("logger")
    assert logger is not None
    assert logger.findtext("level") == "information"
    assert logger.findtext("console") == "1"
    assert {e.tag for e in logger if e.get("remove")} == {"log", "errorlog"}


def test_janusgraph_health_uses_a_tool_the_image_has() -> None:
    test = _load(SOURCE)["services"]["janusgraph"]["healthcheck"]["test"]
    assert "nc" not in " ".join(test).split()
    assert test[:3] == ["CMD", "bash", "-c"]


@pytest.mark.parametrize("name", ["postgres", "age"])
def test_a_postgres_healthcheck_asks_over_tcp(name: str) -> None:
    """On a fresh volume the image first runs a temporary server on the Unix socket only:
    ``pg_isready`` over the socket reports that one ready, before the real server listens."""
    test = " ".join(_load(SOURCE)["services"][name]["healthcheck"]["test"])
    assert "pg_isready -h 127.0.0.1" in test
