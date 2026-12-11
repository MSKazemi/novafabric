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
"""Tenant and run_id are single object-key segments.

Both are placed verbatim between ``/`` separators and read back by splitting
on ``/``. Before this check, tenant ``acme/x`` wrote under ``capsules/acme/…``
(attributed to tenant ``acme``) and its chain log nested inside tenant
``acme``'s run ``x``, so ``list_capsules("acme", "x")`` returned the other
tenant's capsules.
"""

from __future__ import annotations

import logging

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import (
    derive_key,
    derive_novaseal_key,
    validate_key_component,
)
from novafabric.object_capsule_store.exceptions import ChainIntegrityError
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter, _version_key
from novafabric.object_capsule_store.models import ManifestCommit

_SHA = "ab" * 32

_BAD_SEGMENTS = [
    "",
    ".",
    "..",
    "acme/x",
    "/acme",
    "acme/",
    "..\\acme",
    "acme\x00",
    "acme\n",
    "acme\x7f",
]


# ---------------------------------------------------------------------------
# Success: ordinary identifiers are unchanged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["org", "acme-eu", "tenant_a", "run-2026.12.11", "r:1", "a b"])
def test_ordinary_segments_are_accepted(value: str) -> None:
    assert validate_key_component("tenant", value) == value


def test_derive_key_is_unchanged_for_a_valid_tenant() -> None:
    assert derive_key("org", _SHA) == f"capsules/org/{_SHA[:4]}/{_SHA}/data.zst"
    assert derive_novaseal_key("org", _SHA) == f"capsules/org/{_SHA[:4]}/{_SHA}/novaseal.json"


def test_chain_round_trips_for_valid_segments() -> None:
    adapter = InMemoryWormAdapter()
    writer = ManifestChainWriter(adapter)
    writer.append("org", "run-1", f"capsules/org/{_SHA[:4]}/{_SHA}/data.zst", _SHA)
    assert [c.version for c in writer.read_chain("org", "run-1")] == [1]


# ---------------------------------------------------------------------------
# Failure: a separator, dot segment, empty value or control char is refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", _BAD_SEGMENTS)
def test_bad_segments_are_refused(value: str) -> None:
    with pytest.raises(ValueError, match="tenant"):
        validate_key_component("tenant", value)


@pytest.mark.parametrize("value", _BAD_SEGMENTS)
def test_derive_key_refuses_a_bad_tenant(value: str) -> None:
    with pytest.raises(ValueError):
        derive_key(value, _SHA)
    with pytest.raises(ValueError):
        derive_novaseal_key(value, _SHA)


@pytest.mark.parametrize(("tenant", "run_id"), [("acme/x", "r"), ("acme", "x/r"), ("", "r"), ("acme", "")])
def test_chain_writer_refuses_bad_segments_before_writing(tenant: str, run_id: str) -> None:
    adapter = InMemoryWormAdapter()
    writer = ManifestChainWriter(adapter)
    with pytest.raises(ValueError):
        writer.append(tenant, run_id, f"capsules/acme/{_SHA[:4]}/{_SHA}/data.zst", _SHA)
    with pytest.raises(ValueError):
        writer.read_chain(tenant, run_id)
    assert adapter.all_keys() == []


@pytest.mark.parametrize(("tenant", "run_id"), [("acme/x", "r"), ("acme", "x/r")])
def test_put_capsule_refuses_before_any_upload(store, mem_adapter, tenant: str, run_id: str) -> None:
    """A bad run_id used to fail only at step 5, after data + seal were written."""
    with pytest.raises(ValueError):
        store.put_capsule(tenant=tenant, run_id=run_id, content_bytes=b"payload")
    assert mem_adapter.all_keys() == []


def test_put_capsule_wal_path_refuses_too(store_no_seal, mem_adapter, mem_wal) -> None:
    with pytest.raises(ValueError):
        store_no_seal.put_capsule(tenant="acme", run_id="x/r", content_bytes=b"payload")
    assert mem_adapter.all_keys() == []
    assert mem_wal.total_count() == 0


# ---------------------------------------------------------------------------
# Edge: a chain already nested under another chain's prefix is not read
# ---------------------------------------------------------------------------


def _foreign_commit(adapter: InMemoryWormAdapter, count: int = 1) -> None:
    """Simulate a chain written before validation: tenant 'acme/x', run 'r'.

    Its keys sit under ``_capsule_log/acme/x/r/``, i.e. nested inside tenant
    'acme''s run 'x' chain prefix.
    """
    for version in range(1, count + 1):
        commit = ManifestCommit(
            version=version,
            timestamp_ms=version,
            operation="put",
            capsule_uri=f"capsules/acme/x/{_SHA[:4]}/{_SHA}/data.zst",
            capsule_sha256=_SHA,
            run_id="r",
            tenant="acme/x",
        )
        adapter.put_log_object(
            f"_capsule_log/acme/x/r/{version:010d}.json",
            commit.model_dump_json().encode("utf-8"),
        )


def test_read_chain_does_not_read_a_nested_foreign_chain(caplog: pytest.LogCaptureFixture) -> None:
    adapter = InMemoryWormAdapter()
    _foreign_commit(adapter)
    writer = ManifestChainWriter(adapter)
    with caplog.at_level(logging.WARNING):
        assert writer.read_chain("acme", "x") == []
    assert "skipped 1 nested key(s)" in caplog.text


def test_well_formed_chain_beside_a_nested_chain_reads_cleanly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """acme/x's own chain used to fail ChainIntegrityError on the nested commits."""
    adapter = InMemoryWormAdapter()
    writer = ManifestChainWriter(adapter)
    writer.append("acme", "x", f"capsules/acme/{_SHA[:4]}/{_SHA}/data.zst", _SHA)
    writer.append("acme", "x", f"capsules/acme/{_SHA[:4]}/{_SHA}/data.zst", _SHA)
    _foreign_commit(adapter, count=3)

    with caplog.at_level(logging.WARNING):
        commits = writer.read_chain("acme", "x")

    assert [c.version for c in commits] == [1, 2]
    assert {(c.tenant, c.run_id) for c in commits} == {("acme", "x")}
    assert "skipped 3 nested key(s)" in caplog.text


def test_append_ignores_a_nested_chain_s_versions() -> None:
    """A fresh writer took the nested chain's highest version as this chain's head.

    With acme/x at version 1 and a nested chain at version 3, the next append
    computed version 4, could not read predecessor 3 under acme/x and raised.
    """
    adapter = InMemoryWormAdapter()
    ManifestChainWriter(adapter).append(
        "acme", "x", f"capsules/acme/{_SHA[:4]}/{_SHA}/data.zst", _SHA
    )
    _foreign_commit(adapter, count=3)

    commit = ManifestChainWriter(adapter).append(
        "acme", "x", f"capsules/acme/{_SHA[:4]}/{_SHA}/data.zst", _SHA
    )

    assert commit.version == 2
    assert adapter.object_exists(_version_key("acme", "x", 2))


def test_read_chain_without_nesting_logs_no_skip(caplog: pytest.LogCaptureFixture) -> None:
    adapter = InMemoryWormAdapter()
    writer = ManifestChainWriter(adapter)
    writer.append("acme", "x", f"capsules/acme/{_SHA[:4]}/{_SHA}/data.zst", _SHA)
    with caplog.at_level(logging.WARNING):
        assert len(writer.read_chain("acme", "x")) == 1
    assert "nested key" not in caplog.text


def test_list_capsules_never_returns_another_tenants_capsules(store, mem_adapter) -> None:
    _foreign_commit(mem_adapter)
    assert store.list_capsules(tenant="acme", run_id="x") == []
    receipt = store.put_capsule(tenant="acme", run_id="x", content_bytes=b"own payload")
    assert receipt.version == 1
    uris = store.list_capsules(tenant="acme", run_id="x")
    assert len(uris) == 1
    assert not uris[0].startswith("capsules/acme/x/")


def test_read_chain_refuses_a_commit_copied_from_another_run() -> None:
    adapter = InMemoryWormAdapter()
    writer = ManifestChainWriter(adapter)
    writer.append("org", "r1", f"capsules/org/{_SHA[:4]}/{_SHA}/data.zst", _SHA)
    adapter.put_log_object(_version_key("org", "r2", 1), adapter.get_object(_version_key("org", "r1", 1)))
    with pytest.raises(ChainIntegrityError, match="run_id='r1'"):
        writer.read_chain("org", "r2")
    # Without verification the caller asked for raw commits and gets them.
    assert len(writer.read_chain("org", "r2", verify_integrity=False)) == 1
