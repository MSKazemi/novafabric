"""A storage outage is not the row's fault: it must never dead-letter a pending capsule."""

from __future__ import annotations

import sqlite3

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.exceptions import (
    ChainCommitConflict,
    ChainIntegrityError,
    WormPolicyViolation,
)
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.novaseal_client import (
    NovaSealDisabledClient,
    NovaSealLeaf,
)

_MAX_ATTEMPTS = 2


class _Signer:
    def sign(self, capsule_sha256: str) -> NovaSealLeaf:
        return NovaSealLeaf(
            leaf_hash="leaf", signed_at="2026-07-14T00:00:00Z", dsse_envelope_bytes=b"{}"
        )


class _Flaky(InMemoryWormAdapter):
    """Raises ``error`` on reads of data objects and siblings while it is set."""

    def __init__(self) -> None:
        super().__init__()
        self.error: BaseException | None = None
        self.log_error: BaseException | None = None
        self.reads = 0

    def get_object(self, key: str) -> bytes:
        is_log = key.startswith("_capsule_log/")
        if not is_log:
            self.reads += 1
        error = self.log_error if is_log else self.error
        if error is not None:
            raise error
        return super().get_object(key)


def _botocore_errors() -> list[BaseException]:
    try:
        from botocore.exceptions import (  # noqa: PLC0415 — optional dependency
            ClientError,
            ConnectTimeoutError,
            EndpointConnectionError,
            NoCredentialsError,
            ReadTimeoutError,
            ResponseStreamingError,
        )
    except ImportError:
        return []

    def answer(code: str, status: int) -> ClientError:
        return ClientError(
            {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
            "GetObject",
        )

    return [
        EndpointConnectionError(endpoint_url="http://store.invalid"),
        ConnectTimeoutError(endpoint_url="http://store.invalid"),
        ReadTimeoutError(endpoint_url="http://store.invalid"),
        ResponseStreamingError(error=OSError("cut")),
        NoCredentialsError(),
        answer("SlowDown", 503),
        answer("InternalError", 500),
        answer("AccessDenied", 403),
        answer("ExpiredToken", 400),
        answer("NoSuchBucket", 404),
    ]


def _wrapped_timeout() -> BaseException:
    error = RuntimeError("could not unwrap")
    error.__context__ = TimeoutError("kms")
    return error


_STORE_ERRORS: list[BaseException] = [
    ConnectionError("down"),
    TimeoutError("slow"),
    OSError("no route to host"),
    WormPolicyViolation("could not read back the Object Lock"),
    ChainCommitConflict("t", "r", 3),
    sqlite3.OperationalError("database is locked"),
    _wrapped_timeout(),
    *_botocore_errors(),
]


def _pending(adapter: InMemoryWormAdapter, wal: LocalWal, *payloads: bytes) -> list[str]:
    down = ObjectCapsuleStore(adapter, NovaSealDisabledClient(), wal)  # type: ignore[arg-type]
    return [down.put_capsule("t", "r", p).capsule_uri for p in payloads]


def _store(adapter: InMemoryWormAdapter, wal: LocalWal) -> ObjectCapsuleStore:
    return ObjectCapsuleStore(
        adapter,
        _Signer(),  # type: ignore[arg-type]
        wal,
        max_wal_attempts=_MAX_ATTEMPTS,
    )


@pytest.mark.parametrize("error", _STORE_ERRORS, ids=lambda e: f"{type(e).__name__}-{e}"[:60])
def test_a_store_outage_is_not_counted_and_the_capsule_drains_after_it(
    error: BaseException,
) -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    (uri,) = _pending(adapter, wal, b"payload")
    store = _store(adapter, wal)

    adapter.error = error
    for _ in range(_MAX_ATTEMPTS + 2):
        assert store.drain_wal() == 0
    assert store.pending_signature_count() == 1
    assert store.dead_lettered_count() == 0

    adapter.error = None
    assert store.drain_wal() == 1
    assert store.list_capsules("t", "r") == [uri]
    wal.close()


def test_an_outage_reading_the_chain_predecessor_is_not_counted() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    first, second = _pending(adapter, wal, b"one", b"two")
    store = _store(adapter, wal)
    assert store.drain_wal(limit=1) == 1

    adapter.log_error = ConnectionError("down")
    for _ in range(_MAX_ATTEMPTS + 2):
        assert store.drain_wal() == 0
    assert store.dead_lettered_count() == 0

    adapter.log_error = None
    assert store.drain_wal() == 1
    assert store.list_capsules("t", "r") == [first, second]
    wal.close()


def test_a_damaged_chain_is_still_dead_lettered() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    _pending(adapter, wal, b"one", b"two")
    store = _store(adapter, wal)
    assert store.drain_wal(limit=1) == 1

    adapter.log_error = ChainIntegrityError("t", "r", "gap")
    for _ in range(_MAX_ATTEMPTS):
        store.drain_wal()
    assert store.dead_lettered_count() == 1
    wal.close()


def _poison_errors() -> list[BaseException]:
    errors: list[BaseException] = [FileNotFoundError("gone"), ValueError("bad row")]
    try:
        from botocore.exceptions import ClientError  # noqa: PLC0415 — optional dependency
    except ImportError:
        return errors
    return [*errors, ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")]


@pytest.mark.parametrize("error", _poison_errors(), ids=lambda e: type(e).__name__)
def test_a_poison_row_is_dead_lettered_visible_and_requeueable(error: BaseException) -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    (uri,) = _pending(adapter, wal, b"payload")
    store = _store(adapter, wal)

    adapter.error = error
    for _ in range(_MAX_ATTEMPTS):
        store.drain_wal()
    reads = adapter.reads
    assert store.drain_wal() == 0
    assert adapter.reads == reads  # not retried: a poison row does not loop
    assert store.pending_signature_count() == 0
    assert store.dead_lettered_count() == 1
    ((row_id, entry),) = store.dead_lettered_entries()
    assert entry.capsule_uri == uri

    adapter.error = None
    assert store.requeue_dead_lettered(row_id) == 1
    assert store.dead_lettered_count() == 0
    assert store.drain_wal() == 1
    assert store.list_capsules("t", "r") == [uri]
    wal.close()


def test_requeue_resets_the_attempts_and_leaves_other_rows_alone() -> None:
    wal = LocalWal(":memory:")
    done = wal.enqueue("u0", "s", "t", "r")
    dead = wal.enqueue("u1", "s", "t", "r")
    other = wal.enqueue("u2", "s", "t", "r")
    wal.mark_drained(done)
    for row_id in (dead, other):
        wal.record_failure(row_id)
        wal.mark_poisoned(row_id)

    assert wal.requeue_poisoned(done) == 0
    assert wal.requeue_poisoned(dead) == 1
    assert [r for r, _ in wal.pending_entries()] == [dead]
    assert [r for r, _ in wal.poisoned_entries()] == [other]
    assert wal.record_failure(dead) == 1
    assert wal.requeue_poisoned() == 1
    assert wal.poisoned_count() == 0
    wal.close()


def test_a_drainer_tick_stops_after_two_reads_with_no_answer() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    _pending(adapter, wal, b"one", b"two", b"three", b"four")
    store = _store(adapter, wal)
    adapter.error = ConnectionError("down")
    adapter.reads = 0

    result = store._drainer_tick(100, lambda: False)

    assert (result.attempted, result.drained, adapter.reads) == (2, 0, 2)
    assert store.pending_signature_count() == 4
    wal.close()


def test_the_dead_lettered_gauge_counts_what_pending_no_longer_does() -> None:
    prometheus_client = pytest.importorskip("prometheus_client")
    from novafabric.object_capsule_store import (  # noqa: PLC0415
        register_wal_signature_gauges,
    )

    adapter, wal = _Flaky(), LocalWal(":memory:")
    _pending(adapter, wal, b"payload")
    store = _store(adapter, wal)
    registry = prometheus_client.CollectorRegistry()
    register_wal_signature_gauges(store, registry)
    name = "nova_object_store_dead_lettered_signatures"
    assert registry.get_sample_value(name) == 0

    adapter.error = FileNotFoundError("gone")
    for _ in range(_MAX_ATTEMPTS):
        store.drain_wal()
    assert registry.get_sample_value(name) == 1
    assert registry.get_sample_value("nova_object_store_pending_signatures") == 0
    wal.close()
