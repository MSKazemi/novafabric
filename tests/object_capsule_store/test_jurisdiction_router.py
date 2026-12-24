"""Jurisdiction routing (ADR-0247 slice 1).

The properties, one test each: placement follows the tenant→jurisdiction
map; an unroutable jurisdiction fails closed at write time (never lands
elsewhere — the load-bearing rule); unmapped tenants keep today's behavior
via the default pool; the ADR-0077 residency gate finally has a consumer —
cross-border reads deny by default and pass with a directional grant; the
config loader validates its shape.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.compliance.sovereignty import ResidencyPolicy
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256, derive_key
from novafabric.object_capsule_store.jurisdiction_router import (
    JurisdictionRoutingAdapter,
    JurisdictionRoutingError,
    ResidencyReadDenied,
    load_jurisdiction_config,
)
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter


def _put(adapter, key: str, payload: bytes) -> None:
    adapter.put_object(key, payload, compute_sha256(payload), retention_days=1)


@pytest.fixture()
def region_setup() -> tuple[JurisdictionRoutingAdapter, InMemoryWormAdapter, InMemoryWormAdapter, InMemoryWormAdapter]:
    eu = InMemoryWormAdapter()
    us = InMemoryWormAdapter()
    default = InMemoryWormAdapter()
    router = JurisdictionRoutingAdapter(
        routes={"EU": eu, "US": us},
        tenant_jurisdictions={"acme": "EU", "globex": "US", "initech": "MARS"},
        default=default,
        residency_policy=ResidencyPolicy(allow_cross_read={"EU": ["CH"]}),
    )
    return router, eu, us, default


def test_writes_land_in_their_region(region_setup) -> None:
    router, eu, us, default = region_setup
    _put(router, "capsules/acme/aa/s1/data.zst", b"eu-bytes")
    _put(router, "capsules/globex/bb/s2/data.zst", b"us-bytes")
    _put(router, "capsules/unmapped/cc/s3/data.zst", b"default-bytes")

    assert eu.object_exists("capsules/acme/aa/s1/data.zst")
    assert not us.object_exists("capsules/acme/aa/s1/data.zst")
    assert us.object_exists("capsules/globex/bb/s2/data.zst")
    assert default.object_exists("capsules/unmapped/cc/s3/data.zst")

    # Reads resolve through the same map.
    assert router.get_object("capsules/acme/aa/s1/data.zst") == b"eu-bytes"
    assert router.get_object("capsules/globex/bb/s2/data.zst") == b"us-bytes"


def test_unroutable_jurisdiction_fails_closed(region_setup) -> None:
    router, *_ = region_setup
    # initech maps to MARS, for which no backend exists: the write must be
    # refused, never silently placed elsewhere.
    with pytest.raises(JurisdictionRoutingError, match="MARS"):
        _put(router, "capsules/initech/dd/s4/data.zst", b"lost-bytes")


def test_no_default_makes_unmapped_fail_closed() -> None:
    router = JurisdictionRoutingAdapter(
        routes={"EU": InMemoryWormAdapter()},
        tenant_jurisdictions={},
        default=None,
    )
    with pytest.raises(JurisdictionRoutingError, match="no default"):
        _put(router, "capsules/anyone/aa/s/data.zst", b"x")


def test_residency_gate_denies_by_default_and_honors_grants(region_setup) -> None:
    router, *_ = region_setup
    _put(router, "capsules/acme/aa/s1/data.zst", b"eu-bytes")

    # Same jurisdiction: always allowed.
    assert router.get_object_checked("capsules/acme/aa/s1/data.zst", "EU") == b"eu-bytes"
    # Granted direction (EU data readable from CH).
    assert router.get_object_checked("capsules/acme/aa/s1/data.zst", "CH") == b"eu-bytes"
    # Ungranted direction: denied, with the reason carried.
    with pytest.raises(ResidencyReadDenied, match="denied"):
        router.get_object_checked("capsules/acme/aa/s1/data.zst", "US")


def test_apply_identical_refuses_cross_region_pairs(region_setup) -> None:
    router, *_ = region_setup
    payload = b"pair"
    with pytest.raises(JurisdictionRoutingError, match="to one backend"):
        router.apply_identical(
            "capsules/acme/aa/s1/data.zst", payload, compute_sha256(payload),
            "capsules/globex/bb/s2/data.zst", payload, compute_sha256(payload),
            retention_days=1,
        )


_LOG_KEYS = [
    "_capsule_log/acme/run-1/0000000001.json",
    "_capsule_log/acme/run-1/0000000001.checkpoint.ndjson",
]


@pytest.mark.parametrize("key", _LOG_KEYS)
@pytest.mark.parametrize("writer", ["put_log_object", "put_log_object_if_absent"])
def test_chain_log_operations_follow_the_write(region_setup, writer: str, key: str) -> None:
    router, eu, us, default = region_setup
    getattr(router, writer)(key, b"commit")

    assert eu.all_keys() == [key]
    assert us.all_keys() == default.all_keys() == []
    assert router.object_exists(key)
    assert router.get_object(key) == b"commit"
    assert router.list_objects("_capsule_log/acme/run-1/") == [key]
    assert list(router.iter_objects("_capsule_log/")) == [key]

    router.delete_object(key)
    assert not router.object_exists(key)
    assert eu.all_keys() == []


def test_chain_log_is_readable_without_a_default_backend() -> None:
    router = JurisdictionRoutingAdapter(
        routes={"EU": InMemoryWormAdapter()}, tenant_jurisdictions={"acme": "EU"}
    )
    router.put_log_object(_LOG_KEYS[0], b"commit")
    assert router.object_exists(_LOG_KEYS[0])
    assert router.get_object(_LOG_KEYS[0]) == b"commit"
    router.delete_object(_LOG_KEYS[0])
    assert not router.object_exists(_LOG_KEYS[0])


def test_manifest_chain_round_trips_in_the_tenant_region(region_setup) -> None:
    router, eu, us, default = region_setup
    for sha in ("a" * 64, "b" * 64):
        ManifestChainWriter(router).append("acme", "run-1", derive_key("acme", sha), sha)

    # A fresh writer has no version cache: it lists and reads through the router.
    commits = ManifestChainWriter(router).read_chain("acme", "run-1")

    assert [c.version for c in commits] == [1, 2]
    assert len(eu.all_keys()) == 2
    assert us.all_keys() == default.all_keys() == []


def test_unmapped_tenant_chain_log_uses_the_default(region_setup) -> None:
    router, eu, us, default = region_setup
    key = "_capsule_log/unmapped/run-1/0000000001.json"
    router.put_log_object(key, b"commit")

    assert default.all_keys() == [key]
    assert eu.all_keys() == us.all_keys() == []
    assert router.object_exists(key)
    assert router.get_object(key) == b"commit"
    assert router.get_object_checked(key, "US") == b"commit"
    router.delete_object(key)
    assert default.all_keys() == []


@pytest.mark.parametrize(
    "key",
    ["capsules/initech/dd/s4/data.zst", "_capsule_log/initech/run-1/0000000001.json"],
)
def test_unroutable_keys_fail_closed_on_every_key_operation(region_setup, key: str) -> None:
    router, _, _, default = region_setup
    default.put_log_object(key, b"must-not-be-served")
    for operation in (
        lambda: router.put_log_object(key, b"x"),
        lambda: router.put_log_object_if_absent(key, b"x"),
        lambda: _put(router, key, b"x"),
        lambda: router.get_object(key),
        lambda: router.get_object_checked(key, "MARS"),
        lambda: router.object_exists(key),
        lambda: router.delete_object(key),
    ):
        with pytest.raises(JurisdictionRoutingError, match="MARS"):
            operation()
    assert default.get_object(key) == b"must-not-be-served"


@pytest.mark.parametrize("key", ["_capsule_log/anyone/run-1/1.json", "_capsule_log/acme"])
def test_no_default_refuses_unmapped_chain_log_keys(key: str) -> None:
    router = JurisdictionRoutingAdapter(
        routes={"EU": InMemoryWormAdapter()}, tenant_jurisdictions={"acme": "EU"}
    )
    for operation in (
        lambda: router.put_log_object(key, b"x"),
        lambda: router.get_object(key),
        lambda: router.object_exists(key),
        lambda: router.delete_object(key),
    ):
        with pytest.raises(JurisdictionRoutingError, match="no default"):
            operation()


def test_mapped_tenant_chain_log_never_falls_back_to_the_default(region_setup) -> None:
    router, _, _, default = region_setup
    default.put_log_object(_LOG_KEYS[0], b"stray")

    assert not router.object_exists(_LOG_KEYS[0])
    with pytest.raises(FileNotFoundError):
        router.get_object(_LOG_KEYS[0])
    router.delete_object(_LOG_KEYS[0])
    assert default.get_object(_LOG_KEYS[0]) == b"stray"
    # Listing still spans every backend, so a stray object stays visible.
    assert router.list_objects("_capsule_log/acme/") == [_LOG_KEYS[0]]


@pytest.mark.parametrize("key", _LOG_KEYS)
def test_residency_gate_covers_chain_log_reads(region_setup, key: str) -> None:
    router, *_ = region_setup
    router.put_log_object(key, b"commit")

    assert router.get_object_checked(key, "EU") == b"commit"
    assert router.get_object_checked(key, "CH") == b"commit"
    with pytest.raises(ResidencyReadDenied, match="denied"):
        router.get_object_checked(key, "US")


def test_config_loader_roundtrip(tmp_path: Path) -> None:
    cfg = tmp_path / "jurisdictions.yaml"
    cfg.write_text(
        "tenants:\n  acme: EU\n  globex: US\nallow_cross_read:\n  EU: [CH]\n"
    )
    tenants, policy = load_jurisdiction_config(cfg)
    assert tenants == {"acme": "EU", "globex": "US"}
    assert policy.allow_cross_read == {"EU": ["CH"]}


def test_config_loader_rejects_bad_shape(tmp_path: Path) -> None:
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("tenants:\n  acme: [not, a, tag]\n")
    with pytest.raises(ValueError, match="tenant"):
        load_jurisdiction_config(cfg)


# A mapped tenant name the key parser can never return used to match no key,
# so with a default backend its writes landed there instead of its region.
@pytest.mark.parametrize(
    "tenant", ["Acme Corp", "_ops", "acme/eu", "-acme", "a" * 129, "acme@eu", ""]
)
def test_unresolvable_mapped_tenant_is_refused_at_construction(tenant: str) -> None:
    with pytest.raises(ValueError, match="can never be resolved"):
        JurisdictionRoutingAdapter(
            routes={"EU": InMemoryWormAdapter()},
            tenant_jurisdictions={"acme": "EU", tenant: "EU"},
            default=InMemoryWormAdapter(),
        )


def test_unresolvable_tenant_from_a_config_file_is_refused(tmp_path: Path) -> None:
    cfg = tmp_path / "jurisdictions.yaml"
    cfg.write_text('tenants:\n  "Acme Corp": EU\n')
    tenants, policy = load_jurisdiction_config(cfg)
    with pytest.raises(ValueError, match="Acme Corp"):
        JurisdictionRoutingAdapter(
            routes={"EU": InMemoryWormAdapter()},
            tenant_jurisdictions=tenants,
            default=InMemoryWormAdapter(),
            residency_policy=policy,
        )


@pytest.mark.parametrize("tenant", ["acme", "Acme-Corp", "acme.eu", "tenant_01", "a" * 128, "9lives"])
def test_resolvable_tenant_names_still_route_to_their_region(tenant: str) -> None:
    eu = InMemoryWormAdapter()
    default = InMemoryWormAdapter()
    router = JurisdictionRoutingAdapter(
        routes={"EU": eu}, tenant_jurisdictions={tenant: "EU"}, default=default
    )
    key = f"capsules/{tenant}/aa/s1/data.zst"
    _put(router, key, b"eu-bytes")
    assert eu.all_keys() == [key]
    assert default.all_keys() == []


def test_apply_identical_writes_a_same_jurisdiction_pair(region_setup) -> None:
    router, eu, us, _ = region_setup
    a, b = "capsules/acme/aa/s1/data.zst", "capsules/acme/bb/s2/data.zst"
    router.apply_identical(a, b"one", compute_sha256(b"one"), b, b"two", compute_sha256(b"two"), 1)

    assert eu.object_exists(a) and eu.object_exists(b)
    assert not us.object_exists(a) and not us.object_exists(b)
