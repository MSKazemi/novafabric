"""A storage outage is not the row's fault: it must never dead-letter a pending capsule."""

from __future__ import annotations

import datetime
import sqlite3
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.client import ObjectCapsuleStore
from novafabric.object_capsule_store.exceptions import (
    ChainCommitConflict,
    ChainIntegrityError,
    WormPolicyViolation,
)
from novafabric.object_capsule_store.local_wal import LocalWal
from novafabric.object_capsule_store.novaseal_client import (
    NovaSealClient,
    NovaSealDisabledClient,
    NovaSealLeaf,
)
from novafabric.object_capsule_store.worm.base import WormPutResult
from novafabric.trust.novaseal import KeyConfig, NovaSeal

_MAX_ATTEMPTS = 2


class _Signer:
    calls = 0

    def sign(self, capsule_sha256: str) -> NovaSealLeaf:
        self.calls += 1
        return NovaSealLeaf(
            leaf_hash="leaf", signed_at="2026-07-14T00:00:00Z", dsse_envelope_bytes=b"{}"
        )


class _Flaky(InMemoryWormAdapter):
    """Raises ``error`` on reads of data objects and siblings while it is set."""

    def __init__(self) -> None:
        super().__init__()
        self.error: BaseException | None = None
        self.log_error: BaseException | None = None
        self.put_error: BaseException | None = None
        self.broken: dict[str, BaseException] = {}
        self.reads = 0

    def get_object(self, key: str) -> bytes:
        is_log = key.startswith("_capsule_log/")
        if not is_log:
            self.reads += 1
        error = self.log_error if is_log else self.broken.get(key, self.error)
        if error is not None:
            raise error
        return super().get_object(key)

    def put_object(
        self,
        key: str,
        data: bytes,
        sha256_hex: str,
        retention_days: int,
        content_type: str = "application/octet-stream",
    ) -> WormPutResult:
        if self.put_error is not None:
            raise self.put_error
        return super().put_object(key, data, sha256_hex, retention_days, content_type)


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
    # A local key file or login token file that is not there, not a missing object.
    FileNotFoundError(2, "No such file or directory", "/etc/nova/kek"),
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
    return [
        *errors,
        ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject"),
        ClientError({"Error": {"Code": "InvalidCiphertextException"}}, "Decrypt"),
    ]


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


# One error for each way a tick goes on: an answer that refuses, and no answer.
@pytest.mark.parametrize(
    ("error", "failing"),
    [(WormPolicyViolation("denied"), 5), (ConnectionError("down"), 2)],
    ids=["refused", "no-answer"],
)
def test_rows_that_keep_failing_do_not_hold_back_the_rows_behind_them(
    error: BaseException, failing: int
) -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    uris = _pending(adapter, wal, *(b"%d" % i for i in range(failing + 3)))
    store = _store(adapter, wal)
    adapter.broken = dict.fromkeys(uris[:failing], error)

    for _ in range(6):
        store._drainer_tick(failing, lambda: False)

    assert store.list_capsules("t", "r") == uris[failing:]
    assert store.pending_signature_count() == failing
    assert store.dead_lettered_count() == 0
    wal.close()


def test_a_limited_drain_goes_on_after_the_last_row_and_wraps() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    first, second, third = _pending(adapter, wal, b"1", b"2", b"3")
    store = _store(adapter, wal)
    adapter.broken = {first: ConnectionError("down")}

    assert store.drain_wal(limit=2) == 1  # first fails, second drains
    assert store.drain_wal(limit=2) == 1  # third drains, then back to first
    adapter.broken = {}
    assert store.drain_wal(limit=2) == 1
    assert store.list_capsules("t", "r") == [second, third, first]
    wal.close()


def test_a_novaseal_outage_keeps_the_drain_at_the_oldest_row() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    uris = _pending(adapter, wal, b"1", b"2", b"3")
    down = ObjectCapsuleStore(adapter, NovaSealDisabledClient(), wal)  # type: ignore[arg-type]
    for _ in range(2):
        down._drainer_tick(10, lambda: False)
    down._novaseal = _Signer()  # type: ignore[assignment]

    assert down.drain_wal(limit=10) == 3
    assert down.list_capsules("t", "r") == uris
    wal.close()


def test_an_unwritable_wal_stops_the_pass_and_signs_once() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    uris = _pending(adapter, wal, b"1", b"2", b"3")
    store = _store(adapter, wal)
    signer = _Signer()
    store._novaseal = signer  # type: ignore[assignment]
    wal._conn.execute("PRAGMA query_only = ON")

    for _ in range(3):
        result = store._drainer_tick(10, lambda: False)
        assert (result.attempted, result.drained) == (1, 0)
    assert signer.calls == 1
    assert store.list_capsules("t", "r") == []

    wal._conn.execute("PRAGMA query_only = OFF")
    assert store.drain_wal() == 3
    assert signer.calls == 3
    assert store.list_capsules("t", "r") == uris
    wal.close()


def test_an_unwritable_wal_leaves_a_poison_row_pending() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    _pending(adapter, wal, b"1")
    store = _store(adapter, wal)
    adapter.error = FileNotFoundError("gone")
    wal._conn.execute("PRAGMA query_only = ON")

    for _ in range(_MAX_ATTEMPTS + 1):
        assert store.drain_wal() == 0
    assert store.pending_signature_count() == 1
    wal.close()


def test_a_row_committed_but_not_marked_is_not_committed_again() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    uris = _pending(adapter, wal, b"1", b"2")
    store = _store(adapter, wal)
    signer = _Signer()
    store._novaseal = signer  # type: ignore[assignment]
    wal._conn.execute(
        "CREATE TRIGGER full BEFORE UPDATE OF drained ON wal_entries "
        "BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )

    for _ in range(3):
        assert store.drain_wal() == 0
    assert signer.calls == 1
    assert store.list_capsules("t", "r") == uris[:1]

    wal._conn.execute("DROP TRIGGER full")
    assert store.drain_wal() == 2
    assert store.list_capsules("t", "r") == uris
    wal.close()


def test_a_refused_upload_is_not_signed_again_even_after_a_restart() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    (uri,) = _pending(adapter, wal, b"1")
    store = _store(adapter, wal)
    signer = _Signer()
    store._novaseal = signer  # type: ignore[assignment]
    adapter.put_error = WormPolicyViolation("denied")
    for _ in range(3):
        assert store.drain_wal() == 0

    adapter.put_error = None
    restarted = _store(adapter, wal)
    restarted._novaseal = signer  # type: ignore[assignment]
    assert restarted.drain_wal() == 1
    assert signer.calls == 1
    assert restarted.list_capsules("t", "r") == [uri]
    wal.close()


def test_a_requeued_capsule_that_was_stored_again_is_listed_once() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    (uri,) = _pending(adapter, wal, b"payload")
    store = _store(adapter, wal)
    adapter.error = ValueError("bad row")
    for _ in range(_MAX_ATTEMPTS):
        store.drain_wal()
    adapter.error = None

    store.put_capsule("t", "r", b"payload")
    assert store.requeue_dead_lettered() == 1
    assert store.drain_wal() == 1
    assert store.list_capsules("t", "r") == [uri]
    assert store.pending_signature_count() == 0
    wal.close()


def test_new_rows_do_not_keep_a_failed_row_from_being_retried() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    (first,) = _pending(adapter, wal, b"first")
    store = _store(adapter, wal)
    adapter.broken = {first: ConnectionError("down")}
    assert store.drain_wal(limit=2) == 0
    adapter.broken = {}

    for i in range(3):  # as many new rows as a pass takes, every time
        _pending(adapter, wal, b"a%d" % i, b"b%d" % i)
        store.drain_wal(limit=2)

    assert first in store.list_capsules("t", "r")
    wal.close()


def test_an_unreadable_older_commit_does_not_dead_letter_a_retried_row() -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    *_, third = _pending(adapter, wal, b"1", b"2", b"3")
    store = _store(adapter, wal)
    assert store.drain_wal(limit=2) == 2
    adapter._store[adapter.list_objects("_capsule_log/t/r/")[0]] = b"not json"
    adapter.put_error = WormPolicyViolation("denied")
    assert store.drain_wal() == 0
    adapter.put_error = None

    assert store.drain_wal() == 1
    assert store.dead_lettered_count() == 0
    assert store._chain.has_put("t", "r", third)
    wal.close()


def _sealer(directory: Path, log: Path) -> NovaSeal:
    """A real local-key NovaSeal; the key in *directory* is made on first use."""
    key_path, cert_path = directory / "seal.key", directory / "seal.crt"
    if not key_path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "wal-drain-test")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        key_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    config = KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path))
    return NovaSeal(config=config, tsa_url="", db_path=str(log))


@pytest.mark.parametrize(
    ("key", "log", "leaves"),
    [("first", "first.db", 1), ("first", "other.db", 1), ("other", "first.db", 2)],
    ids=["same-key-and-log", "other-log", "other-key"],
)
def test_a_saved_leaf_is_used_only_while_key_and_log_hold_it(
    tmp_path: Path, key: str, log: str, leaves: int
) -> None:
    adapter, wal = _Flaky(), LocalWal(":memory:")
    (uri,) = _pending(adapter, wal, b"payload")
    adapter.put_error = WormPolicyViolation("denied")
    with _sealer(tmp_path / "first", tmp_path / "first.db") as sealer:
        ObjectCapsuleStore(adapter, NovaSealClient(sealer), wal).drain_wal()
    adapter.put_error = None

    with _sealer(tmp_path / key, tmp_path / log) as sealer:
        store = ObjectCapsuleStore(adapter, NovaSealClient(sealer), wal)
        assert store.drain_wal() == 1
        assert store.list_capsules("t", "r") == [uri]
        assert sealer._merkle.tree_size() == leaves
    wal.close()


@pytest.mark.parametrize("index", ["x", "", "-1", str(2**64)])
def test_a_damaged_saved_log_position_is_signed_again_not_waited_for(index: str) -> None:
    class _Seal:
        def holds_leaf(self, leaf_index: int, leaf_hash: str, keyid: str) -> bool:
            raise AssertionError("a position that is not one must not be looked up")

    leaf = NovaSealLeaf(
        leaf_hash="leaf",
        signed_at="2026-07-14T00:00:00Z",
        dsse_envelope_bytes=b"{}",
        log_ref={"log_index": index, "log_hash": "h", "keyid": "k"},
    )
    assert NovaSealClient(_Seal()).is_current(leaf) is False
