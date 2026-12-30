"""Two databases of one new server: both first starts create the same two roles."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator

import psycopg
import pytest
from _docker_image import started_container

from novafabric.metadata_store.cli import run_alembic_upgrade
from novafabric.metadata_store.postgres import PostgresMetadataStore

pytestmark = pytest.mark.xdist_group("metadata-store-postgres")


@pytest.fixture(scope="function")
def postgres_url() -> Iterator[str]:
    """A server of its own: the roles must not exist yet."""
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers not installed")

    with started_container(
        "Postgres container", lambda: PostgresContainer("postgres:16-alpine")
    ) as container:
        url: str = container.get_connection_url()
        yield url.replace("postgresql+psycopg2://", "postgresql://")


def _bootstrap(dsn: str) -> None:
    PostgresMetadataStore(dsn).bootstrap()


def _migrate(dsn: str) -> None:
    ok, detail = run_alembic_upgrade("postgres", dsn=dsn, revision="v001")
    if not ok:
        raise RuntimeError(detail)


@pytest.mark.parametrize("role", ["novafabric_app", "novafabric_migrator"])
@pytest.mark.parametrize("start", [_bootstrap, _migrate])
def test_a_role_another_database_creates_meanwhile_is_used(
    postgres_url: str, start: Callable[[str], None], role: str
) -> None:
    name = f"second_{uuid.uuid4().hex[:12]}"
    parts = psycopg.conninfo.conninfo_to_dict(postgres_url)
    second = "postgresql://{user}:{password}@{host}:{port}/".format(**parts) + name
    failures: list[BaseException] = []

    def run() -> None:
        try:
            start(second)
        except BaseException as exc:  # noqa: BLE001 - shown by the assert below
            failures.append(exc)

    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        with psycopg.connect(postgres_url) as first:
            first.execute(f"CREATE ROLE {role}")  # checked, created, not committed yet
            thread = threading.Thread(target=run)
            thread.start()
            waiting = "SELECT 1 FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'"
            deadline = time.monotonic() + 60
            while not admin.execute(waiting, (name,)).fetchone():
                assert thread.is_alive(), failures
                assert time.monotonic() < deadline, "the second start never reached CREATE ROLE"
                time.sleep(0.05)
            first.commit()
            thread.join(60)
        try:
            assert not thread.is_alive()
            assert not failures
        finally:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
