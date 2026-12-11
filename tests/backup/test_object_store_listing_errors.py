"""Object-store listing failures are a named create error, never a traceback.

``collect_object_store_listing`` defined ``ObjectStoreListingError`` but never
raised it. A backend that could not be enumerated, a head commit that could not
be read or parsed, or (``--deep``) a chain that failed integrity escaped raw
from ``create_backup``: ``nova backup create --profile manifest`` printed a
traceback and never raised the ``ops.backup.failed`` alert. Version stems were
also parsed with ``int()``, which accepts ``1_0`` or ``+5`` and could pin a head
that was never written.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from novafabric.backup.create import BackupCreateError, create_backup
from novafabric.backup.object_store_manifest import (
    BackendFingerprint,
    ObjectStoreListingError,
    collect_object_store_listing,
)
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.manifest_chain import (
    ManifestChainWriter,
    _version_key,
)

FP = BackendFingerprint(backend_tag="local")


def _seeded(adapter: InMemoryWormAdapter | None = None) -> InMemoryWormAdapter:
    adapter = adapter or InMemoryWormAdapter()
    writer = ManifestChainWriter(adapter)
    for i in range(4):
        payload = f"tenant-a/run-1/{i}".encode()
        sha = compute_sha256(payload)
        uri = f"capsules/tenant-a/{sha[:4]}/{sha}/data.zst"
        adapter.put_object(uri, payload, sha256_hex=sha, retention_days=1)
        writer.append("tenant-a", "run-1", capsule_uri=uri, capsule_sha256=sha)
    return adapter


def _overwrite(adapter: InMemoryWormAdapter, key: str, data: bytes) -> None:
    adapter._store[key] = data  # type: ignore[attr-defined]


def test_a_healthy_bucket_is_listed() -> None:
    listing = collect_object_store_listing(_seeded(), FP)

    assert listing.totals == {"tenants": 1, "runs": 1, "commits": 4}


def test_an_unparsable_head_commit_names_the_run() -> None:
    adapter = _seeded()
    head = max(k for k in adapter.all_keys() if k.startswith("_capsule_log/tenant-a/run-1/"))
    _overwrite(adapter, head, b"not json")

    with pytest.raises(ObjectStoreListingError, match="tenant-a/run-1"):
        collect_object_store_listing(adapter, FP)


def test_deep_reports_a_broken_chain_as_a_listing_error() -> None:
    adapter = _seeded()
    key = _version_key("tenant-a", "run-1", 2)
    commit = json.loads(adapter.get_object(key))
    commit["capsule_sha256"] = "b" * 64
    _overwrite(adapter, key, json.dumps(commit).encode())

    # Shallow reads only the head, so it does not see the mid-chain edit.
    collect_object_store_listing(adapter, FP)
    with pytest.raises(ObjectStoreListingError, match="tenant-a/run-1"):
        collect_object_store_listing(adapter, FP, deep=True)


class _Unreachable(InMemoryWormAdapter):
    def iter_objects(self, prefix: str) -> Iterator[str]:
        raise ConnectionError("bucket endpoint refused the connection")


def test_an_unreachable_bucket_is_a_listing_error() -> None:
    with pytest.raises(ObjectStoreListingError, match="cannot enumerate"):
        collect_object_store_listing(_Unreachable(), FP)


@pytest.mark.parametrize("stray", ["1_0.json", "+9.json", "-1.json", " 7.json"])
def test_a_stray_version_name_is_not_pinned_as_the_head(stray: str) -> None:
    adapter = _seeded()
    before = collect_object_store_listing(adapter, FP).tenants[0].runs[0]
    adapter.put_log_object(f"_capsule_log/tenant-a/run-1/{stray}", b"{}")

    run = collect_object_store_listing(adapter, FP).tenants[0].runs[0]

    assert run.commit_count == before.commit_count == 4
    assert run.head_version == before.head_version
    assert run.head_commit_sha256 == before.head_commit_sha256


def test_create_turns_a_listing_error_into_a_create_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    home = tmp_path / "home"
    home.mkdir()
    conn = sqlite3.connect(home / "registry.db")
    conn.executescript("CREATE TABLE schema_version (version INTEGER PRIMARY KEY);")
    conn.close()
    out = tmp_path / "m.tar.gz"

    with pytest.raises(BackupCreateError, match="Cannot list the object store") as info:
        create_backup(out, home=home, profile="manifest", adapter=_Unreachable())

    assert isinstance(info.value.__cause__, ObjectStoreListingError)
    assert not out.exists()
