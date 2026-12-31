"""``GET /api/storage/manifest-chain`` shows the chain that the product writes.

The route used to list ``manifest_*.jsonl`` files in a local folder. Nothing writes such
files: :class:`ManifestChainWriter` keeps one chain per tenant and run in the object store,
so the route said "no entries" about a store that held them.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter, make_adapter
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
from novafabric.object_capsule_store.worm.s3 import reading_until
from novafabric.serve import object_store_view
from novafabric.serve.app import create_app

TOKEN = "testtoken"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
BUCKET = "chain-bucket"
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "NOVA_OCS_BACKEND", "NOVA_S3_BUCKET", "NOVA_S3_ENDPOINT_URL", "NOVA_S3_ACCESS_KEY",
        "NOVA_S3_SECRET_KEY", "NOVA_OBJECT_STORE_PATH", "NOVA_OBJECT_STORE_ENCRYPTION",
        "AWS_PROFILE", "AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "y")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    capsules = tmp_path / "runs"
    capsules.mkdir()
    return TestClient(create_app(token=TOKEN, capsule_dir=capsules, db_path=tmp_path / "r.db"))


@pytest.fixture()
def bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """An empty moto bucket that the server's settings name."""
    moto = pytest.importorskip("moto")
    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    with moto.mock_aws():
        import boto3

        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=BUCKET, ObjectLockEnabledForBucket=True)
        yield s3


def _append(writer: ManifestChainWriter, tenant: str, run_id: str, operation: str = "put") -> Any:
    digest = hashlib.sha256(f"{tenant}/{run_id}".encode()).hexdigest()
    return writer.append(
        tenant, run_id, capsule_uri=f"capsules/{tenant}/{digest}", capsule_sha256=digest,
        operation=operation,
    )


def _key(tenant: str, run_id: str, version: int) -> str:
    return f"_capsule_log/{tenant}/{run_id}/{version:010d}.json"


def _chain(client: TestClient, limit: int = 20) -> dict[str, Any]:
    response = client.get(f"/api/storage/manifest-chain?limit={limit}", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


def _stored(s3: Any) -> dict[str, str]:
    return {o["Key"]: o["ETag"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])}


class _Timed(InMemoryWormAdapter):
    """In memory, with the store time of each key set by the order it was first written."""

    def __init__(self) -> None:
        super().__init__()
        self.times: dict[str, datetime] = {}
        self.read: list[str] = []

    def put_log_object_if_absent(self, key: str, data: bytes) -> str:
        token = super().put_log_object_if_absent(key, data)
        self.times[key] = T0 + timedelta(minutes=len(self.times))
        return token

    def iter_objects_with_time(self, prefix: str) -> Iterator[tuple[str, datetime | None]]:
        for key in self.list_objects(prefix):
            yield key, self.times.get(key)

    def get_object(self, key: str) -> bytes:
        self.read.append(key)
        return super().get_object(key)


@pytest.fixture()
def timed(monkeypatch: pytest.MonkeyPatch) -> _Timed:
    adapter = _Timed()
    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    monkeypatch.setattr(object_store_view, "make_adapter", lambda backend, **_: adapter)
    return adapter


def test_the_chain_the_writer_wrote_is_shown(client: TestClient, bucket: Any) -> None:
    writer = ManifestChainWriter(make_adapter("s3"))
    _append(writer, "acme", "run-1")
    head = _append(writer, "acme", "run-1", operation="tombstone")
    other = _append(writer, "globex", "run-2")
    before = _stored(bucket)

    answer = _chain(client)

    assert (answer["configured"], answer["available"]) == (True, True)
    assert not {"error", "unreadable_entries", "truncated"} & set(answer)
    entries = {(e["tenant"], e["run_id"]): e for e in answer["entries"]}
    assert set(entries) == {("acme", "run-1"), ("globex", "run-2")}
    for commit in (head, other):
        entry = entries[(commit.tenant, commit.run_id)]
        assert entry["version"] == commit.version
        assert entry["operation"] == commit.operation
        assert entry["hash"] == hashlib.sha256(commit.model_dump_json().encode()).hexdigest()[:12]
        assert entry["size_bytes"] == len(commit.model_dump_json().encode())
        written = datetime.fromisoformat(entry["timestamp"])
        assert abs(written.timestamp() * 1000 - commit.timestamp_ms) < 1000
    assert _stored(bucket) == before, "the read changed the store"


def test_an_empty_store_has_no_entries(client: TestClient, bucket: Any) -> None:
    assert _chain(client) == {"configured": True, "available": True, "entries": []}


def test_a_damaged_newest_record_is_counted_and_no_older_one_stands_in(
    client: TestClient, bucket: Any
) -> None:
    writer = ManifestChainWriter(make_adapter("s3"))
    _append(writer, "acme", "run-1")
    _append(writer, "acme", "run-1")
    _append(writer, "acme", "run-2")
    bucket.put_object(Bucket=BUCKET, Key=_key("acme", "run-1", 2), Body=b'{"version": 2,')

    answer = _chain(client)

    assert [e["run_id"] for e in answer["entries"]] == ["run-2"]
    assert answer["unreadable_entries"] == 1


def test_a_record_of_another_chain_is_not_shown_as_this_one(
    client: TestClient, bucket: Any
) -> None:
    writer = ManifestChainWriter(make_adapter("s3"))
    commit = _append(writer, "acme", "run-1")
    bucket.put_object(
        Bucket=BUCKET, Key=_key("acme", "run-9", 1), Body=commit.model_dump_json().encode()
    )

    answer = _chain(client)

    assert [e["run_id"] for e in answer["entries"]] == ["run-1"]
    assert answer["unreadable_entries"] == 1


def test_an_oversized_record_is_not_read_whole(
    client: TestClient, bucket: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _append(ManifestChainWriter(make_adapter("s3")), "acme", "run-1")
    monkeypatch.setattr(object_store_view, "MAX_CHAIN_ENTRY_BYTES", 10)

    answer = _chain(client)

    assert (answer["entries"], answer["unreadable_entries"]) == ([], 1)


def test_the_newest_chains_are_read_and_only_those(client: TestClient, timed: _Timed) -> None:
    writer = ManifestChainWriter(timed)
    for run_id in ("c", "a", "b"):
        _append(writer, "acme", run_id)
    _append(writer, "acme", "c")  # c is now the newest, then b, then a
    timed.read.clear()

    answer = _chain(client, limit=2)

    assert {e["run_id"] for e in answer["entries"]} == {"c", "b"}
    assert sorted(timed.read) == [_key("acme", "b", 1), _key("acme", "c", 2)]
    assert "truncated" not in answer


def test_a_cut_listing_is_said_and_no_half_listed_chain_is_shown(
    client: TestClient, timed: _Timed, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = ManifestChainWriter(timed)
    _append(writer, "acme", "a")
    _append(writer, "acme", "b")
    _append(writer, "acme", "b")
    monkeypatch.setattr(object_store_view, "MAX_STORE_FILES", 3)
    assert "truncated" not in _chain(client), "three objects are not over a limit of three"

    monkeypatch.setattr(object_store_view, "MAX_STORE_FILES", 2)
    answer = _chain(client)

    # b's second version is past the cut: its first must not be shown as its newest.
    assert [e["run_id"] for e in answer["entries"]] == ["a"]
    assert answer["truncated"] is True


def test_a_legacy_nested_commit_is_counted(client: TestClient, timed: _Timed) -> None:
    timed.put_log_object_if_absent("_capsule_log/acme/x/r/0000000001.json", b"{}")

    answer = _chain(client)

    assert (answer["entries"], answer["unreadable_entries"]) == ([], 1)


@pytest.mark.parametrize(
    ("backend", "said", "command"),
    [
        (None, "NOVA_OCS_BACKEND", True),
        ("local", "NOVA_OCS_BACKEND", True),
        ("secret-looking-value", "NOVA_OCS_BACKEND", True),
        ("azure_blob", "azure_blob", False),
        ("gcs", "gcs", False),
        ("s3", "NOVA_S3_BUCKET", True),
    ],
)
def test_a_server_that_cannot_read_a_chain_says_so(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    backend: str | None,
    said: str,
    command: bool,
) -> None:
    if backend is not None:
        monkeypatch.setenv("NOVA_OCS_BACKEND", backend)

    answer = _chain(client)

    assert (answer["configured"], answer["available"], answer["entries"]) == (False, False, [])
    assert said in answer["unavailable_reason"]
    assert "secret-looking-value" not in str(answer)
    assert ("nova rebuild-metadata-db" in answer.get("command", "")) is command


def test_a_store_that_cannot_be_listed_is_an_error_not_an_empty_chain(
    client: TestClient, bucket: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_S3_BUCKET", "no-such-bucket")

    answer = _chain(client)

    assert answer["error"] == "could not read manifest chain"
    assert answer["entries"] == []


def test_an_encrypted_store_setting_keeps_the_chain_readable(
    client: TestClient, bucket: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kek = tmp_path / "kek"
    kek.write_bytes(bytes(32))
    monkeypatch.setenv("NOVA_OBJECT_STORE_ENCRYPTION", "1")
    monkeypatch.setenv("NOVA_OBJECT_STORE_KEK_PATH", str(kek))
    _append(ManifestChainWriter(make_adapter("s3")), "acme", "run-1")

    assert [e["run_id"] for e in _chain(client)["entries"]] == ["run-1"]


def test_stats_do_not_report_zero_chunks(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Nothing writes chunk files, so none found is not a count of the store."""
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    monkeypatch.setattr(object_store_view._paths, "object_store_dir", lambda: store)

    data = client.get("/api/storage/stats", headers=AUTH).json()

    assert (data["total_chunks"], data["total_size_bytes"]) == (None, None)


def _denied(key: str) -> Exception:
    from botocore.exceptions import ClientError

    message = f"not allowed on {key} in bucket hidden-bucket-name"
    return ClientError({"Error": {"Code": "AccessDenied", "Message": message}}, "GetObject")


@pytest.mark.parametrize("refused", [1, 2])
def test_an_object_the_store_refuses_is_counted_and_the_rest_is_shown(
    client: TestClient, timed: _Timed, monkeypatch: pytest.MonkeyPatch, refused: int
) -> None:
    writer = ManifestChainWriter(timed)
    _append(writer, "acme", "run-1")
    _append(writer, "acme", "run-2")
    denied = [_key("acme", f"run-{n}", 1) for n in range(1, refused + 1)]

    def get_object(key: str) -> bytes:
        if key in denied:
            raise _denied(key)
        return InMemoryWormAdapter.get_object(timed, key)

    monkeypatch.setattr(timed, "get_object", get_object)

    answer = _chain(client)

    assert [e["run_id"] for e in answer["entries"]] == ["run-2"][: 2 - refused]
    assert answer["unreadable_entries"] == refused
    assert "error" not in answer
    assert "hidden-bucket-name" not in str(answer) and "AccessDenied" not in str(answer)


def test_reads_over_the_limit_are_refused_at_once(
    client: TestClient, timed: _Timed, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = object_store_view.MAX_CHAIN_READS
    release, inside = threading.Event(), threading.Semaphore(0)

    def listing(prefix: str) -> Iterator[tuple[str, datetime | None]]:
        inside.release()
        release.wait(timeout=20)
        yield from ()

    monkeypatch.setattr(timed, "iter_objects_with_time", listing)
    statuses: list[int] = []

    def read() -> None:
        statuses.append(client.get("/api/storage/manifest-chain", headers=AUTH).status_code)

    held = [threading.Thread(target=read, daemon=True) for _ in range(limit)]
    for thread in held:
        thread.start()
    try:
        for _ in held:
            assert inside.acquire(timeout=10), "a read under the limit did not start"
        over = threading.Thread(target=read, daemon=True)
        over.start()
        over.join(timeout=5)
        assert statuses == [429], "the read over the limit was not refused at once"
        refused = client.get("/api/storage/manifest-chain", headers=AUTH)
        assert refused.headers["retry-after"] and "Try again" in refused.json()["detail"]
    finally:
        release.set()
        for thread in held:
            thread.join(timeout=10)
    assert statuses == [429, *[200] * limit]
    assert _chain(client)["entries"] == [], "the places were not given back"


def test_a_slow_listing_stops_at_its_time_and_says_so(
    client: TestClient, timed: _Timed, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = ManifestChainWriter(timed)
    for number in range(40):
        _append(writer, "acme", f"run-{number:02d}")
    listing = timed.iter_objects_with_time

    def slow(prefix: str) -> Iterator[tuple[str, datetime | None]]:
        for item in listing(prefix):
            time.sleep(0.05)
            yield item

    monkeypatch.setattr(timed, "iter_objects_with_time", slow)
    monkeypatch.setattr(object_store_view, "CHAIN_LISTING_SECONDS", 0.3)

    answer = _chain(client, limit=100)

    assert answer["timed_out"] is True
    assert 0 < len(answer["entries"]) < 20, "the listing went on past its time"


def test_slow_fetches_stop_at_the_time_of_the_read_and_the_newest_are_shown(
    client: TestClient, timed: _Timed, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = ManifestChainWriter(timed)
    for number in range(20):
        _append(writer, "acme", f"run-{number:02d}")

    def slow(key: str) -> bytes:
        time.sleep(0.1)
        return InMemoryWormAdapter.get_object(timed, key)

    monkeypatch.setattr(timed, "get_object", slow)
    monkeypatch.setattr(object_store_view, "CHAIN_READ_SECONDS", 0.35)

    answer = _chain(client, limit=100)

    shown = [e["run_id"] for e in answer["entries"]]
    assert answer["timed_out"] is True and 0 < len(shown) < 10
    assert set(shown) == {f"run-{n:02d}" for n in range(20 - len(shown), 20)}
    assert "unreadable_entries" not in answer, "a record not fetched is not a damaged one"


def test_the_view_asks_for_short_timeouts_and_writers_keep_theirs(
    client: TestClient, bucket: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[Any] = []

    def spy(backend: str, **kwargs: Any) -> Any:
        made.append(make_adapter(backend, **kwargs))
        return made[-1]

    monkeypatch.setattr(object_store_view, "make_adapter", spy)
    _chain(client)

    view = made[0]._client.meta.config
    assert (view.connect_timeout, view.read_timeout) == (5, 5)
    assert view.retries["total_max_attempts"] == 2
    writer: Any = make_adapter("s3")
    kept = writer._client.meta.config
    assert (kept.connect_timeout, kept.read_timeout) == (10, 60)
    assert "total_max_attempts" not in (kept.retries or {}) or kept.retries != view.retries


@pytest.mark.parametrize(
    ("backend", "missing"),
    [("s3", "NOVA_S3_BUCKET"), ("minio", "NOVA_S3_ENDPOINT_URL")],
)
def test_the_reason_names_the_missing_setting_and_no_value(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, backend: str, missing: str
) -> None:
    monkeypatch.setenv("NOVA_OCS_BACKEND", backend)
    for name in ("BUCKET", "ENDPOINT_URL", "ACCESS_KEY", "SECRET_KEY"):
        if f"NOVA_S3_{name}" != missing:
            monkeypatch.setenv(f"NOVA_S3_{name}", f"value-of-{name}")

    answer = _chain(client)

    assert missing in answer["unavailable_reason"]
    assert "value-of-" not in str(answer)


class _DrippingStore(ThreadingHTTPServer):
    """An S3 endpoint on localhost with two chains, one part of it slow.

    That part arrives a byte at a time, never slower than a read timeout allows. Neither
    the in-memory adapter nor moto has a socket that can do that. ``slow_part`` is the
    older record's ``body``, its response ``headers``, the ``listing``, or its body sent
    ``unframed``: with no length and no chunking, so that only the close ends it.
    """

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _DrippingHandler)
        written = _Timed()
        writer = ManifestChainWriter(written)
        _append(writer, "acme", "slow")
        _append(writer, "acme", "fast")
        self.slow, self.fast = _key("acme", "slow", 1), _key("acme", "fast", 1)
        self.records = {key: written.get_object(key) for key in (self.slow, self.fast)}
        self.times = written.times
        self.slow_part = "body"
        #: Set: what is still dripping is hung up on.
        self.stopped = threading.Event()
        #: Set: the slow part has been asked for and is now dripping.
        self.stalled = threading.Event()


class _DrippingHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _DrippingStore

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        key = unquote(url.path).removeprefix(f"/{BUCKET}").lstrip("/")
        listing = "list-type=2" in url.query
        if listing:
            rows = "".join(
                f"<Contents><Key>{k}</Key><LastModified>{t:%Y-%m-%dT%H:%M:%S}.000Z"
                f"</LastModified><Size>{len(self.server.records[k])}</Size></Contents>"
                for k, t in self.server.times.items()
                if k in self.server.records
            )
            body = f"<ListBucketResult><IsTruncated>false</IsTruncated>{rows}</ListBucketResult>"
            data = body.encode()
        else:
            data = self.server.records[key]
        part = self.server.slow_part
        slow = part == "listing" if listing else key == self.server.slow and part != "listing"
        framing = f"Content-Length: {len(data)}"
        if slow and part == "unframed":
            framing = "Connection: close"
            self.close_connection = True
        head = f"HTTP/1.1 200 OK\r\nx-pad: {'a' * 400}\r\n{framing}\r\n\r\n".encode()
        try:
            if not slow:
                self.wfile.write(head + data)
            elif part == "headers":
                self._drip(head)
                self.wfile.write(data)
            else:
                self.wfile.write(head)
                self._drip(data)
        except OSError:  # one side hung up
            self.close_connection = True

    def _drip(self, data: bytes) -> None:
        self.server.stalled.set()
        for byte in data:  # several hundred bytes: far longer than any limit here
            self.wfile.write(bytes([byte]))
            self.wfile.flush()
            if self.server.stopped.wait(0.05):
                raise ConnectionAbortedError("the test is over")


@pytest.fixture()
def dripping(monkeypatch: pytest.MonkeyPatch) -> Iterator[_DrippingStore]:
    store = _DrippingStore()
    threading.Thread(target=store.serve_forever, daemon=True).start()
    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    monkeypatch.setenv("NOVA_S3_BUCKET", BUCKET)
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", f"http://127.0.0.1:{store.server_port}")
    yield store
    store.stopped.set()
    store.shutdown()
    store.server_close()


def test_a_record_that_drips_is_cut_off_at_the_time_of_the_read(
    client: TestClient, dripping: _DrippingStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Long enough for the listing and the fast record on a loaded machine; the slow record
    # drips for far longer than the bound below.
    assert len(dripping.records[dripping.slow]) * 0.05 > 12
    monkeypatch.setattr(object_store_view, "CHAIN_READ_SECONDS", 6.0)

    started = time.monotonic()
    answer = _chain(client, limit=100)

    assert time.monotonic() - started < 10, "the read waited for the whole record"
    assert answer["timed_out"] is True
    assert [e["run_id"] for e in answer["entries"]] == ["fast"]
    assert not {"error", "unreadable_entries"} & set(answer)


@pytest.mark.parametrize("how", ["get_object", "iter_object_chunks"])
def test_both_ways_of_reading_an_object_are_cut_off(
    dripping: _DrippingStore, how: str
) -> None:
    adapter: Any = make_adapter("s3")  # the encrypting adapter reads with get_object

    started = time.monotonic()
    with reading_until(started + 0.5), pytest.raises(TimeoutError):
        list(getattr(adapter, how)(dripping.slow))

    assert time.monotonic() - started < 6
    assert adapter.get_object(dripping.fast) == dripping.records[dripping.fast]


#: The calls that add to a chain in the object store.
_CHAIN_WRITES = {
    "ObjectCapsuleStore", "put_capsule", "reconcile_orphans",
    "put_log_object", "put_log_object_if_absent",
}


def test_no_part_of_the_product_writes_the_chain() -> None:
    """The Storage views and the docs say that only a user's own Python code writes it.

    A failure here means that this changed: change what they say.
    """
    import novafabric

    package = Path(novafabric.__file__).parent
    writers = []
    for source in package.rglob("*.py"):
        if source.relative_to(package).parts[0] == "object_capsule_store":
            continue  # the library itself
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = node.func
            name = getattr(called, "attr", getattr(called, "id", ""))
            if name in _CHAIN_WRITES:
                writers.append(f"{source.relative_to(package)}:{node.lineno} {name}")
    assert writers == []


@pytest.mark.parametrize("how", ["get_object", "iter_object_chunks"])
def test_a_body_with_no_length_that_is_cut_is_not_taken_as_whole(
    dripping: _DrippingStore, how: str
) -> None:
    dripping.slow_part = "unframed"
    adapter: Any = make_adapter("s3")

    with reading_until(time.monotonic() + 0.5), pytest.raises(TimeoutError):
        list(getattr(adapter, how)(dripping.slow))


def test_a_damaged_record_that_came_late_is_not_called_a_timeout(
    client: TestClient, timed: _Timed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _append(ManifestChainWriter(timed), "acme", "run-1")

    def late_and_cut_short(key: str) -> bytes:
        time.sleep(0.4)
        return InMemoryWormAdapter.get_object(timed, key)[:20]

    monkeypatch.setattr(timed, "get_object", late_and_cut_short)
    monkeypatch.setattr(object_store_view, "CHAIN_READ_SECONDS", 0.2)

    answer = _chain(client)

    assert answer.get("unreadable_entries") == 1
    assert "timed_out" not in answer


def _end_the_time_at_the_stall(
    monkeypatch: pytest.MonkeyPatch, store: _DrippingStore
) -> list[float]:
    """Make the time of the whole read run out when the slow part is asked for, not by the clock.

    What is read before it is then read however slow the machine is. Returns the times the
    view asked for.
    """
    asked: list[float] = []

    @asynccontextmanager
    async def timeout(seconds: float) -> AsyncIterator[None]:
        asked.append(seconds)
        async with asyncio.timeout(None) as limit:

            async def run_out() -> None:
                while not store.stalled.is_set():
                    await asyncio.sleep(0.01)
                limit.reschedule(asyncio.get_running_loop().time())

            watcher = asyncio.create_task(run_out())
            try:
                yield
            finally:
                watcher.cancel()

    view_asyncio = SimpleNamespace(timeout=timeout, to_thread=asyncio.to_thread)
    monkeypatch.setattr(object_store_view, "asyncio", view_asyncio)
    return asked


@pytest.mark.parametrize(("part", "shown"), [("headers", ["fast"]), ("listing", [])])
def test_the_whole_read_is_answered_by_its_time(
    tmp_path: Path,
    dripping: _DrippingStore,
    monkeypatch: pytest.MonkeyPatch,
    part: str,
    shown: list[str],
) -> None:
    dripping.slow_part = part
    # Out of reach: the read's own checks must not end it, only the time of the answer.
    monkeypatch.setattr(object_store_view, "CHAIN_LISTING_SECONDS", 600.0)
    monkeypatch.setattr(object_store_view, "CHAIN_READ_SECONDS", 600.0)
    monkeypatch.setattr("novafabric.serve.app.MAX_CHAIN_READS", 1)
    asked = _end_the_time_at_the_stall(monkeypatch, dripping)
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")

    with TestClient(app) as live:  # one event loop, so a thread can outlive its request
        try:
            # What is slow takes over 20 s to arrive: an answer that waited for it has
            # both runs and no ``timed_out``.
            answer = _chain(live, limit=100)

            assert answer.get("timed_out") is True, "the answer waited for the store"
            assert [e["run_id"] for e in answer["entries"]] == shown
            assert asked == [600.0 + object_store_view.CHAIN_ANSWER_GRACE_SECONDS]
            # The thread is still at the store, so its place is not free.
            busy = live.get("/api/storage/manifest-chain", headers=AUTH)
            assert busy.status_code == 429, busy.text
        finally:
            dripping.stopped.set()
        dripping.slow_part = "none"
        dripping.stalled.clear()
        until = time.monotonic() + 20
        while live.get("/api/storage/manifest-chain", headers=AUTH).status_code == 429:
            assert time.monotonic() < until, "the place was never given back"
            time.sleep(0.2)
