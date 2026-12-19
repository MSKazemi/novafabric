"""No database is written inside a sealed capsule, wherever its path came from.

Database paths come from ``NOVAFABRIC_*`` / ``NOVA_*`` variables, options and
library arguments; each opener refuses before it creates a file or a directory.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from novafabric.capsule._manifest_write import SealedCapsuleError


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture
def sealed(tmp_path: Path) -> Path:
    capsule = tmp_path / "capsule"
    (capsule / ".seal").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: x\n")
    return capsule


def _at(module: str, name: str) -> Any:
    return getattr(importlib.import_module(f"novafabric.{module}"), name)


#: variable -> (value below the capsule, what opens the database the variable names)
BY_VARIABLE: dict[str, tuple[str, Callable[[], object]]] = {
    "NOVAFABRIC_DB_PATH": ("sub/r.db", lambda: _at("registry.store", "get_connection")()),
    "NOVAFABRIC_METADATA_DB_PATH": (
        "sub/m.db",
        lambda: _at("metadata_store.sqlite", "SQLiteMetadataStore")(),
    ),
    "NOVAFABRIC_JOBS_DB": ("sub/j.db", lambda: _at("jobs.store", "JobStore")()),
    "NOVAFABRIC_INCIDENTS_DB_PATH": (
        "sub/i.db",
        lambda: _at("compliance.incident.store", "IncidentStore")().open(),
    ),
    "NOVA_DASHBOARD_DUCKDB_PATH": (
        "sub/d.duckdb",
        lambda: _at("serve.topology.cluster_store", "ClusterStore")(),
    ),
    "NOVAFABRIC_SEAL_DB_PATH": (
        "sub/seal.db",
        lambda: _at("promote.policy_store", "PolicyStore")(
            _at("promote.policy_location", "default_policy_db")()
        ),
    ),
    "NOVAFABRIC_SESSION_DIR": ("sub", lambda: _at("session.index", "rebuild_index")()),
    "NOVAFABRIC_HOME": ("sub", lambda: _at("jobs.store", "JobStore")()),
}

#: Openers handed a path: by ``NOVA_KG_*``, ``NOVAFABRIC_TOOL_PERMISSION_DB_PATH``,
#: ``NOVA_SPKG_PATH``, the server's ``db_path``, an option or a library caller.
BY_PATH: dict[str, Callable[[Path], object]] = {
    "registry": lambda p: _at("registry.store", "get_connection")(p),
    "run index": lambda p: _at("server.capsule_index", "open_index")(p),
    "tool permissions": lambda p: _at("compliance.tool_permission.index", "PermissionEventIndex")(
        p
    ).open(),
    "redaction subjects": lambda p: _at("compliance.pii.index", "RedactionSubjectIndex")(p).open(),
    "kg aliases": lambda p: _at("kg.alias_resolver", "AliasTableResolver")(p),
    "kg review queue": lambda p: _at("kg.review_queue", "HumanReviewQueueWriter")(p),
    "kg ingest tracker": lambda p: _at("kg.ingest_tracker", "IngestTracker")(p),
    "kg graph": lambda p: _at("kg.store", "KGStore")(p),
    "spkg graph": lambda p: _at("kg.spkg.graph_store", "SpkgGraphStore")(p),
    "lineage graph": lambda p: _at("lineage.backends.kuzu", "KuzuLineageStore")(p),
    "usage rollup": lambda p: _at("evidence_fabric.duckdb_accumulator", "DuckDBAccumulator")(p),
    "writer lease": lambda p: _at("ha.lease", "SqliteLeaseStore")(p),
    "erasure queue": lambda p: _at("pii.erasure_queue", "ErasureQueue")(p),
    "data keys": lambda p: _at("pii.dek.store", "DEKStore")(p),
    "offline tokens": lambda p: _at("server.offline_tokens", "_get_conn")(p),
    "nonces": lambda p: _at("trust.novaseal.nonce_store", "NonceStore")(p).record_nonce(1),
    "worm store": lambda p: _at("storage._local_worm", "LocalWormAdapter")(p),
    "kg counter log": lambda p: _at("kg.crdt", "CRDTAccumulator")(wal_path=p),
    "any connect_sqlite caller": lambda p: _at("_sqlite_util", "connect_sqlite")(p),
}


def _skip_without(exc: ImportError) -> None:
    pytest.skip(f"optional backend not installed: {exc.name}")


@pytest.mark.parametrize("variable", sorted(BY_VARIABLE))
def test_a_database_named_by_a_variable_is_refused(
    variable: str, sealed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    below, opener = BY_VARIABLE[variable]
    monkeypatch.setenv("NOVAFABRIC_HOME", str(sealed.parent / "home"))
    monkeypatch.setenv(variable, str(sealed / below))
    before = _tree(sealed)

    try:
        with pytest.raises(SealedCapsuleError, match="Nothing was written"):
            opener()
    except ImportError as exc:
        _skip_without(exc)

    assert _tree(sealed) == before


@pytest.mark.parametrize("name", sorted(BY_PATH))
def test_a_database_given_as_a_path_is_refused(name: str, sealed: Path) -> None:
    before = _tree(sealed)

    try:
        with pytest.raises(SealedCapsuleError, match="Nothing was written"):
            BY_PATH[name](sealed / "sub" / "store.db")
    except ImportError as exc:
        _skip_without(exc)

    assert _tree(sealed) == before


def test_the_query_cache_is_declined_not_written(sealed: Path) -> None:
    before = _tree(sealed)

    assert _at("query.cache", "_open")(sealed / "sub" / "cache.db", write=True) is None
    assert _tree(sealed) == before


def test_a_database_beside_a_sealed_capsule_still_opens(sealed: Path) -> None:
    _at("registry.store", "get_connection")(sealed.parent / "registry.db").close()

    assert (sealed.parent / "registry.db").is_file()
