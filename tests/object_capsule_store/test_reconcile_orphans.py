# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Tests for reconcile_orphans (FR-09)."""

from __future__ import annotations

import hashlib

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import derive_key
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
from novafabric.object_capsule_store.models import ManifestCommit
from novafabric.object_capsule_store.rebuild import reconcile_orphans


def test_no_orphans():
    """No orphans when every data object has a chain commit."""
    adapter = InMemoryWormAdapter()
    tenant, run_id = "t", "r"
    sha = "a" * 64
    key = derive_key(tenant, sha)

    # Upload data
    content = b"capsule content"
    adapter.put_log_object(key, content)

    # Write chain commit
    writer = ManifestChainWriter(adapter)
    writer.append(
        tenant=tenant, run_id=run_id,
        capsule_uri=key, capsule_sha256=sha,
    )

    report = reconcile_orphans(adapter, tenant, dry_run=True)
    assert report.scanned == 1
    assert report.orphans_found == 0


def test_orphan_detected_dry_run():
    """Orphan detected when data object has no chain commit (dry_run=True)."""
    adapter = InMemoryWormAdapter()
    tenant = "org"
    sha = "b" * 64
    key = derive_key(tenant, sha)

    # Upload data but NO chain commit
    adapter.put_log_object(key, b"orphan capsule")

    report = reconcile_orphans(adapter, tenant, dry_run=True)
    assert report.scanned >= 1
    assert report.orphans_found >= 1
    assert report.tombstones_written == 0  # dry_run


def test_orphan_tombstone_written_not_dry_run():
    """Orphan gets tombstone when dry_run=False."""
    adapter = InMemoryWormAdapter()
    tenant = "org"
    sha = "c" * 64
    key = derive_key(tenant, sha)

    adapter.put_log_object(key, b"orphan capsule")

    report = reconcile_orphans(adapter, tenant, dry_run=False)
    assert report.orphans_found >= 1
    assert report.tombstones_written >= 1


def test_no_hard_delete():
    """reconcile_orphans NEVER deletes objects (FR-09: no hard delete)."""
    adapter = InMemoryWormAdapter()
    tenant = "org"
    sha = "d" * 64
    key = derive_key(tenant, sha)
    adapter.put_log_object(key, b"orphan capsule")

    reconcile_orphans(adapter, tenant, dry_run=False)

    # Object must still exist
    assert adapter.object_exists(key)


def _committed_capsule_with_unreadable_chain(adapter: InMemoryWormAdapter, tenant: str) -> str:
    """A capsule that IS committed, in a chain whose second commit file is garbage."""
    sha = "e" * 64
    key = derive_key(tenant, sha)
    adapter.put_log_object(key, b"committed capsule")
    writer = ManifestChainWriter(adapter)
    writer.append(tenant=tenant, run_id="r", capsule_uri=key, capsule_sha256=sha)
    adapter.put_log_object(f"_capsule_log/{tenant}/r/0000000002.json", b"not json")
    return key


def _tombstone_keys(adapter: InMemoryWormAdapter, tenant: str) -> list[str]:
    return adapter.list_objects(f"_capsule_log/{tenant}/_orphan_reconciliation/")


def test_unreadable_chain_writes_no_tombstone_for_its_committed_capsule():
    """A chain read error must not turn its committed capsules into tombstoned orphans."""
    adapter = InMemoryWormAdapter()
    tenant = "org"
    _committed_capsule_with_unreadable_chain(adapter, tenant)

    report = reconcile_orphans(adapter, tenant, dry_run=False)

    assert report.tombstones_written == 0
    assert _tombstone_keys(adapter, tenant) == []
    assert any("Chain read error" in e for e in report.errors)
    assert any("No tombstones written" in e for e in report.errors)


def test_unreadable_chain_blocks_tombstones_for_every_candidate():
    """Which data object the broken chain commits is unknowable, so no candidate is written."""
    adapter = InMemoryWormAdapter()
    tenant = "org"
    _committed_capsule_with_unreadable_chain(adapter, tenant)
    orphan = derive_key(tenant, "f" * 64)
    adapter.put_log_object(orphan, b"real orphan")

    report = reconcile_orphans(adapter, tenant, dry_run=False)

    assert report.scanned == 2
    assert report.orphans_found == 2  # candidates, reported
    assert report.tombstones_written == 0
    assert _tombstone_keys(adapter, tenant) == []


def test_unreadable_chain_in_dry_run_reports_without_the_tombstone_notice():
    adapter = InMemoryWormAdapter()
    tenant = "org"
    _committed_capsule_with_unreadable_chain(adapter, tenant)

    report = reconcile_orphans(adapter, tenant, dry_run=True)

    assert report.tombstones_written == 0
    assert any("Chain read error" in e for e in report.errors)
    assert not any("No tombstones written" in e for e in report.errors)


def test_readable_chains_still_tombstone_a_real_orphan():
    adapter = InMemoryWormAdapter()
    tenant = "org"
    sha = "a" * 64
    committed = derive_key(tenant, sha)
    adapter.put_log_object(committed, b"committed")
    ManifestChainWriter(adapter).append(
        tenant=tenant, run_id="r", capsule_uri=committed, capsule_sha256=sha
    )
    adapter.put_log_object(derive_key(tenant, "b" * 64), b"orphan")

    report = reconcile_orphans(adapter, tenant, dry_run=False)

    assert report.errors == []
    assert report.orphans_found == 1
    assert report.tombstones_written == 1
    assert len(_tombstone_keys(adapter, tenant)) == 1


def _write_raw_chain(
    adapter: InMemoryWormAdapter,
    key_dir: str,
    tenant: str,
    run_id: str,
    uris: list[str],
) -> None:
    """Write a genesis-linked chain under ``_capsule_log/<key_dir>/`` whose records
    name (*tenant*, *run_id*) and commit *uris*, bypassing the writer's
    key-segment validation.

    Models a chain written before tenant and run_id had to be single key
    segments, or commit files copied under another tenant's path.
    """
    prev: str | None = None
    for version, uri in enumerate(uris, start=1):
        commit = ManifestCommit(
            version=version,
            timestamp_ms=1_700_000_000_000 + version,
            operation="put",
            capsule_uri=uri,
            capsule_sha256=uri.split("/")[-2],
            run_id=run_id,
            tenant=tenant,
            prev_commit_hash=prev,
        )
        raw = commit.model_dump_json().encode()
        adapter.put_log_object(f"_capsule_log/{key_dir}/{version:010d}.json", raw)
        prev = hashlib.sha256(raw).hexdigest()


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


@pytest.mark.parametrize(
    ("tenant", "run_id"),
    [("acme/x", "r"), ("acme", "x/r")],
    ids=["slash-in-tenant", "slash-in-run-id"],
)
def test_nested_legacy_chain_is_reported_not_attributed_to_the_key_path(
    tenant: str, run_id: str
):
    """A chain whose tenant or run_id holds "/" is listed as acme's run "x".

    Before the fix its commits were counted as acme/x's, silently. Now they are
    not counted as committed, one error counts the nested commit files under
    the key path, and no tombstone is written. (read_chain reads a chain's
    direct children only, so the nested records are never parsed.)
    """
    adapter = InMemoryWormAdapter()
    committed = derive_key("acme", _sha("ok"))
    adapter.put_log_object(committed, b"committed")
    ManifestChainWriter(adapter).append(
        tenant="acme", run_id="run-0", capsule_uri=committed, capsule_sha256=_sha("ok")
    )
    nested = [derive_key("acme", _sha(f"nested-{i}")) for i in range(3)]
    for uri in nested:
        adapter.put_log_object(uri, b"nested")
    _write_raw_chain(adapter, f"{tenant}/{run_id}", tenant, run_id, nested)

    report = reconcile_orphans(adapter, "acme", dry_run=False)

    mismatch = [e for e in report.errors if e.startswith("Chain identity mismatch")]
    assert len(mismatch) == 1, report.errors
    assert mismatch[0].startswith("Chain identity mismatch acme/x:")
    assert "3 commit file(s) nested" in mismatch[0]
    assert not any(e.startswith("Chain read error") for e in report.errors)
    assert report.scanned == 4
    assert report.orphans_found == 3  # candidates, reported
    assert report.tombstones_written == 0
    assert _tombstone_keys(adapter, "acme") == []
    assert any("No tombstones written" in e for e in report.errors)


def test_commit_files_naming_another_tenant_do_not_hide_an_orphan():
    """Commit files under acme/r that say they belong to evil/r commit nothing for acme."""
    adapter = InMemoryWormAdapter()
    orphan = derive_key("acme", _sha("orphan"))
    adapter.put_log_object(orphan, b"orphan")
    _write_raw_chain(adapter, "acme/r", "evil", "r", [orphan])

    report = reconcile_orphans(adapter, "acme", dry_run=True)

    assert report.orphans_found == 1
    assert report.tombstones_written == 0
    assert any(
        e.startswith("Chain identity mismatch acme/r:") and "'evil'/'r'" in e
        for e in report.errors
    ), report.errors
    assert not any("No tombstones written" in e for e in report.errors)


def test_mismatch_error_is_one_per_chain_not_one_per_commit():
    adapter = InMemoryWormAdapter()
    uris = [derive_key("acme", _sha(f"c-{i}")) for i in range(5)]
    _write_raw_chain(adapter, "acme/r", "acme", "other", uris)

    report = reconcile_orphans(adapter, "acme", dry_run=True)

    mismatch = [e for e in report.errors if e.startswith("Chain identity mismatch")]
    assert len(mismatch) == 1
    assert "5 commit(s)" in mismatch[0]


def test_well_formed_chains_and_the_tombstone_chain_report_no_mismatch():
    """A second pass reads the _orphan_reconciliation chain the first wrote: no false error."""
    adapter = InMemoryWormAdapter()
    tenant = "org"
    sha = "a" * 64
    committed = derive_key(tenant, sha)
    adapter.put_log_object(committed, b"committed")
    ManifestChainWriter(adapter).append(
        tenant=tenant, run_id="r", capsule_uri=committed, capsule_sha256=sha
    )
    adapter.put_log_object(derive_key(tenant, "b" * 64), b"orphan")

    first = reconcile_orphans(adapter, tenant, dry_run=False)
    second = reconcile_orphans(adapter, tenant, dry_run=False)

    assert first.errors == []
    assert first.tombstones_written == 1
    assert second.errors == []
    assert second.orphans_found == 0
    assert second.tombstones_written == 0
