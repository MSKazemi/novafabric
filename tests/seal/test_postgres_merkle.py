"""Tests for PostgresMerkleLog and open_merkle_log() factory — Scale-S4.

Unit tests run without Postgres. Integration + benchmark tests require:
    NOVA_INTEGRATION=1
    NOVA_TEST_POSTGRES_DSN=postgresql://postgres:postgres@localhost:5432/nova_test
"""

from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

INTEGRATION = os.environ.get("NOVA_INTEGRATION") == "1"
PG_DSN = os.environ.get("NOVA_TEST_POSTGRES_DSN", "")
SKIP_INTEGRATION = pytest.mark.skipif(
    not (INTEGRATION and PG_DSN),
    reason="Set NOVA_INTEGRATION=1 and NOVA_TEST_POSTGRES_DSN to run Postgres tests",
)
psycopg = pytest.importorskip("psycopg", reason="psycopg not installed; pip install novafabric[seal-postgres]")


# ---------------------------------------------------------------------------
# Unit: open_merkle_log() factory routing
# ---------------------------------------------------------------------------


class TestOpenMerkleLogFactory:
    def test_sqlite_path_returns_sqlite_log(self, tmp_path):
        from novafabric.trust.novaseal.merkle import MerkleLog, open_merkle_log

        log = open_merkle_log(tmp_path / "test.db")
        assert isinstance(log, MerkleLog)
        log.close()

    def test_sqlite_string_path_returns_sqlite_log(self, tmp_path):
        from novafabric.trust.novaseal.merkle import MerkleLog, open_merkle_log

        log = open_merkle_log(str(tmp_path / "test2.db"))
        assert isinstance(log, MerkleLog)
        log.close()

    def test_postgres_dsn_returns_postgres_log(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog, open_merkle_log

        # open_merkle_log detects the prefix and returns PostgresMerkleLog WITHOUT
        # actually connecting (lazy connect on first use).
        log = open_merkle_log("postgresql://localhost/test")
        assert isinstance(log, PostgresMerkleLog)

    def test_postgres_dsn_prefix_variant(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog, open_merkle_log

        log = open_merkle_log("postgres://localhost/test")
        assert isinstance(log, PostgresMerkleLog)


# ---------------------------------------------------------------------------
# Unit: resolve_merkle_db_uri() — supports DSNs as well as paths
# ---------------------------------------------------------------------------


class TestResolveMerkleDbUri:
    def test_env_var_sqlite_path(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "seal.db"))
        from novafabric.trust.novaseal.config import resolve_merkle_db_uri

        uri = resolve_merkle_db_uri()
        assert uri == str(tmp_path / "seal.db")

    def test_env_var_postgres_dsn(self, monkeypatch):
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", "postgresql://localhost:5432/nova")
        from novafabric.trust.novaseal.config import resolve_merkle_db_uri

        uri = resolve_merkle_db_uri()
        assert uri == "postgresql://localhost:5432/nova"

    def test_returns_string_not_path(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "seal.db"))
        from novafabric.trust.novaseal.config import resolve_merkle_db_uri

        uri = resolve_merkle_db_uri()
        assert isinstance(uri, str)

    def test_default_returns_string(self, monkeypatch):
        monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
        monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
        from novafabric.trust.novaseal.config import resolve_merkle_db_uri

        uri = resolve_merkle_db_uri()
        assert isinstance(uri, str)

    def test_resolve_merkle_db_path_still_works(self, monkeypatch, tmp_path):
        """Backward-compat: resolve_merkle_db_path() still returns Path for file paths."""
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "seal.db"))
        from novafabric.trust.novaseal.config import resolve_merkle_db_path

        p = resolve_merkle_db_path()
        assert isinstance(p, Path)


# ---------------------------------------------------------------------------
# Unit: PostgresMerkleLog constructor — lazy connect, no real DB needed
# ---------------------------------------------------------------------------


class TestPostgresMerkleLogUnit:
    def test_dsn_stored(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog("postgresql://localhost/test")
        assert log._dsn == "postgresql://localhost/test"

    def test_close_before_connect_is_safe(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog("postgresql://localhost/test")
        log.close()  # no connection yet — must not raise


# ---------------------------------------------------------------------------
# Integration: real Postgres operations
# ---------------------------------------------------------------------------


@SKIP_INTEGRATION
class TestPostgresMerkleLogIntegration:
    """Requires a live Postgres instance. Skip without NOVA_INTEGRATION=1."""

    @pytest.fixture(autouse=True)
    def _clean_table(self):
        """Drop and re-create Merkle log tables before each test."""
        conn = psycopg.connect(PG_DSN)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS nova_seal_leaves CASCADE")
            cur.execute("DROP TABLE IF EXISTS nova_seal_tree_heads CASCADE")
            cur.execute("DROP TABLE IF EXISTS nova_seal_log_meta CASCADE")  # ADR-0313
            cur.execute("DROP SEQUENCE IF EXISTS nova_seal_leaf_seq CASCADE")
        conn.close()
        yield

    def test_append_and_read_leaf(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        entry = log.append({"capsule_id": "cap-pg-001", "has_tsr": False})
        assert entry["leaf_index"] == 0
        assert len(entry["leaf_hash"]) == 64
        assert entry["tree_size"] == 1

        leaf = log.get_leaf(0)
        assert leaf is not None
        assert leaf["capsule_id"] == "cap-pg-001"
        log.close()

    def test_run_id_lookup_is_exact(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        log.append({"capsule_id": "cap-pg-old", "has_tsr": False})
        log.append({"capsule_id": "cap-pg-new", "has_tsr": False, "run_id": "run-pg-1"})

        assert log.has_entry_for_run_id("run-pg-1")
        for other in ("", "run-pg-", "%", "cap-pg-new"):
            assert not log.has_entry_for_run_id(other), other
        log.close()

    def test_tree_size(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        assert log.tree_size() == 0
        log.append({"capsule_id": "x"})
        assert log.tree_size() == 1
        log.append({"capsule_id": "y"})
        assert log.tree_size() == 2
        log.close()

    def test_current_root_none_when_empty(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        assert log.current_root() is None
        log.close()

    def test_current_root_set_after_append(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        result = log.append({"capsule_id": "a"})
        assert log.current_root() == result["root_hash"]
        log.close()

    def test_verify_entry_returns_true(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        for i in range(5):
            log.append({"index": i})
        assert log.verify_entry(0) is True
        assert log.verify_entry(4) is True
        log.close()

    def test_verify_consistency_empty(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        result = log.verify_consistency()
        assert result.consistent is True
        assert result.leaf_count == 0
        log.close()

    def test_verify_consistency_100_entries(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        for i in range(100):
            log.append({"i": i, "data": f"entry-{i}"})
        result = log.verify_consistency()
        assert result.consistent is True
        assert result.leaf_count == 100
        assert result.errors == []
        log.close()

    def test_inclusion_proof_valid(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog, verify_inclusion_proof

        log = PostgresMerkleLog(PG_DSN)
        for i in range(8):
            log.append({"i": i})
        root = log.current_root()
        assert root is not None
        proof = log.get_inclusion_proof(3)
        leaf_hash = log.get_leaf_hash(3)
        assert verify_inclusion_proof(
            leaf_hash, 3, proof, root, log.tree_size(), root_version=log.root_version
        )
        log.close()


# ---------------------------------------------------------------------------
# Integration benchmark: 1M entries — regression guard on the documented O(N log N)
# cost of verify_consistency() (the 200 ms target is withdrawn, ADR-0268)
# ---------------------------------------------------------------------------


@SKIP_INTEGRATION
class TestPostgresMerkleLogConcurrencyAndGaps:
    """Reviews trust-evidence-08 and -13: a burned sequence value or two concurrent seals made
    genuine capsules fail verification forever, and a sparse index hid an edited entry."""

    @pytest.fixture(autouse=True)
    def _clean_table(self):
        conn = psycopg.connect(PG_DSN)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS nova_seal_leaves CASCADE")
            cur.execute("DROP TABLE IF EXISTS nova_seal_tree_heads CASCADE")
            cur.execute("DROP TABLE IF EXISTS nova_seal_log_meta CASCADE")
            cur.execute("DROP SEQUENCE IF EXISTS nova_seal_leaf_seq CASCADE")
        conn.close()
        yield

    def test_concurrent_appends_and_a_burned_sequence_value_all_verify(self):
        import threading

        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        first = PostgresMerkleLog(PG_DSN)
        first.append({"capsule_id": "seed"})
        # A rolled-back insert burns a sequence value (the old gap).
        conn = psycopg.connect(PG_DSN)
        with conn.cursor() as cur:
            cur.execute("SELECT nextval('nova_seal_leaf_seq')")
        conn.rollback()
        conn.close()

        results: list[dict] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(n: int) -> None:
            try:
                log = PostgresMerkleLog(PG_DSN)
                out = log.append({"capsule_id": f"cap-{n}"})
                with lock:
                    results.append(out)
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, errors
        log = PostgresMerkleLog(PG_DSN)
        assert log.tree_size() == 9
        indices = sorted(int(r["leaf_index"]) for r in results)
        assert indices == list(range(1, 9)), "dense, unique, gap-free"
        sizes = sorted(int(r["tree_size"]) for r in results)
        assert sizes == list(range(2, 10)), "every append recorded a tree_size a verifier can use"
        for index in range(9):
            assert log.verify_entry(index), f"entry {index} must verify"
        assert log.verify_consistency().consistent

    def test_an_edited_entry_beyond_a_gap_is_detected(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog, _leaf_hash

        log = PostgresMerkleLog(PG_DSN)
        for n in range(3):
            log.append({"capsule_id": f"ok-{n}"})
        # A legacy-style sparse row (index 40) whose entry_json no longer matches its leaf_hash.
        genuine = b'{"capsule_id":"genuine"}'
        conn = psycopg.connect(PG_DSN)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO nova_seal_leaves (leaf_index, leaf_hash, entry_json) VALUES (40, %s, %s)",
                (_leaf_hash(genuine), '{"capsule_id":"EDITED"}'),
            )
        conn.close()

        result = log.verify_consistency()  # small log: every entry is checked
        assert any("leaf 40" in e for e in result.errors), result.errors

    def test_full_audit_skips_the_sampled_leaves_without_a_quadratic_scan(self):
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog

        log = PostgresMerkleLog(PG_DSN)
        for n in range(30):
            log.append({"capsule_id": f"c-{n}"})
        assert log.verify_consistency(full=True).consistent


@SKIP_INTEGRATION
class TestPostgresMerkleLogBenchmark:
    @pytest.fixture(autouse=True)
    def _clean_table(self):
        conn = psycopg.connect(PG_DSN)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS nova_seal_leaves CASCADE")
            cur.execute("DROP TABLE IF EXISTS nova_seal_tree_heads CASCADE")
            cur.execute("DROP TABLE IF EXISTS nova_seal_log_meta CASCADE")  # ADR-0313
            cur.execute("DROP SEQUENCE IF EXISTS nova_seal_leaf_seq CASCADE")
        conn.close()
        yield

    @pytest.mark.parametrize("root_version", [1, 2])
    def test_verify_consistency_1m_entries_regression_baseline(
        self, root_version, monkeypatch, capsys
    ):
        """Regression guard on `verify_consistency()` cost at 1M log entries.

        **This is not the Scale-S4 acceptance criterion, and deliberately no
        longer claims to be.** As written this asserted `p99 < 200 ms`, failed on
        every run it ever made, and was red nightly from 2026-08-05 while
        `docs/releases/v0.38.0.md` told readers the criterion was met.

        Two things were wrong with it:

        1. **The threshold is unreachable, not merely missed.** The default path
           recomputes the Merkle root from all 1M stored leaf hashes — ~1M Python
           SHA-256 calls, measured at 1361 ms in-process with no database
           involved, 6.8x the whole budget. Faster hardware cannot close that.
        2. **`max()` of 5 samples is not a p99.** With n=5 the maximum estimates
           roughly the 83rd percentile. The statistic was misnamed independently
           of what threshold it was compared against.

        So this now measures the worst of N runs and guards against *regression*
        past a measured ceiling, which is a claim the test can actually support.
        A 200 ms gate is not coming back: ADR-0268 (owner decision 2026-10-09)
        keeps the full root recompute as the guarantee and withdraws the target.
        Reaching it would mean verifying sampled inclusion proofs against a
        signed tree head instead — a weaker guarantee, rejected for now. The
        expectation pinned here is the documented cost, bounded by the ceiling
        below; neither the ceiling nor the algorithm should be changed to chase
        the old number.

        The log holds a head for every size, as `append` writes it. One call is
        timed as two values:

        - **newest root**: everything but the pass below, that is the sampled
          entries, reading the leaves and recomputing the newest root.
        - **every head**: reading the stored heads and comparing the one of
          every earlier size, O(N log N).

        Each has its own ceiling, derived below from what the nightly job
        measured on the runner that enforces it.
        """
        from novafabric.trust.novaseal.merkle import PostgresMerkleLog, _leaf_hash, _prefix_roots

        log = PostgresMerkleLog(PG_DSN, root_version=root_version)
        assert log.root_version == root_version  # recorded while the log is empty

        TOTAL = 1_000_000
        entries = [json.dumps({"i": i}, separators=(",", ":")) for i in range(TOTAL)]
        leaf_hashes = [_leaf_hash(entry.encode()) for entry in entries]
        with log._conn.transaction(), log._conn.cursor() as cur:
            with cur.copy(
                "COPY nova_seal_leaves (leaf_index, leaf_hash, entry_json) FROM STDIN"
            ) as copy:
                for row in zip(range(TOTAL), leaf_hashes, entries, strict=True):
                    copy.write_row(row)
            with cur.copy(
                "COPY nova_seal_tree_heads (tree_size, root_hash, root_version) FROM STDIN"
            ) as copy:
                for size, root in enumerate(_prefix_roots(leaf_hashes, root_version), start=1):
                    copy.write_row((size, root, root_version))

        every_head = []
        compare_every_head = PostgresMerkleLog._every_head_errors

        def timed(*args):
            t0 = time.perf_counter()
            errors = compare_every_head(*args)
            every_head.append(time.perf_counter() - t0)
            return errors

        monkeypatch.setattr(PostgresMerkleLog, "_every_head_errors", timed)

        # Worst of N runs, reported as exactly that. The ceilings are regression
        # bounds, NOT acceptance targets, and tightening them toward 200 ms is a
        # code change, not a number change.
        #
        # Where they come from: the slowest single call in nightly runs 149 to 153
        # (2026-12-25 to 2026-12-29) of the postgres-scale job, on the GitHub-hosted
        # ubuntu-24.04 runner with Postgres 16; 5 calls per root version per run,
        # 25 per version. Ceiling = that figure times 1.5, rounded up to a second.
        #
        # Why the slowest call and 1.5: the runner is not one speed. Runs 151 and
        # 153 were about 1.5 to 1.8 times as fast as runs 149, 150 and 152, so a
        # ceiling taken from a typical run would fail on the slower machines. The
        # margin covers a machine slower or busier than those five. The limit of
        # this: on the slower runners it takes a slowdown of about 1.5 to 1.8
        # times to fail, on the faster ones about 2.3 to 3 times.
        ROUNDS = 5
        NEWEST_ROOT_SLOWEST_MS = 2_927
        EVERY_HEAD_SLOWEST_MS = {1: 13_732, 2: 8_130}[root_version]

        def ceiling_ms(slowest_ms):
            return math.ceil(slowest_ms * 1.5 / 1000) * 1000

        REGRESSION_CEILING_MS = ceiling_ms(NEWEST_ROOT_SLOWEST_MS)  # 5 s
        EVERY_HEAD_CEILING_MS = ceiling_ms(EVERY_HEAD_SLOWEST_MS)  # v1 21 s, v2 13 s

        whole = []
        for _ in range(ROUNDS):
            t0 = time.perf_counter()
            result = log.verify_consistency()
            whole.append(time.perf_counter() - t0)

        log.close()

        assert len(every_head) == ROUNDS
        newest_root = [total - heads for total, heads in zip(whole, every_head, strict=True)]

        def ms(times):
            return ", ".join(f"{t * 1000:.0f}ms" for t in times)

        with capsys.disabled():  # shown in the nightly log of a passing run too
            print(f"\nverify_consistency() v{root_version}, {TOTAL:,} entries, {ROUNDS} runs")
            print(f"  newest root (limit {REGRESSION_CEILING_MS}ms): {ms(newest_root)}")
            print(f"  every head (limit {EVERY_HEAD_CEILING_MS}ms): {ms(every_head)}")
            print(f"  whole call: {ms(whole)}")
        assert result.leaf_count == TOTAL
        assert result.consistent is True, result.errors
        worst_ms = max(newest_root) * 1000
        assert worst_ms < REGRESSION_CEILING_MS, (
            f"worst of {ROUNDS} verify_consistency() runs at {TOTAL:,} entries, "
            f"without the every-head pass, was {worst_ms:.1f}ms, past the "
            f"{REGRESSION_CEILING_MS}ms regression ceiling (all runs: "
            f"{ms(newest_root)}). This guards against a slowdown of the newest-root "
            f"work, not against the withdrawn 200ms target."
        )
        worst_heads_ms = max(every_head) * 1000
        assert worst_heads_ms < EVERY_HEAD_CEILING_MS, (
            f"worst of {ROUNDS} every-head passes at {TOTAL:,} entries was "
            f"{worst_heads_ms:.1f}ms, past its {EVERY_HEAD_CEILING_MS}ms ceiling "
            f"(all runs: {ms(every_head)})."
        )


# ---------------------------------------------------------------------------
# A read must not leave the sealing connection inside a transaction
# ---------------------------------------------------------------------------


class _StubCursor:
    def __init__(self, conn: "_StubConn") -> None:
        self._conn = conn

    def __enter__(self) -> "_StubCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        # As psycopg with autocommit off: the first statement opens a transaction,
        # and a failed one leaves it open and aborted.
        self._conn.in_transaction = True
        if self._conn.error is not None:
            raise self._conn.error

    def fetchone(self) -> "tuple[str] | None":
        return self._conn.row


class _StubConn:
    def __init__(
        self, row: "tuple[str] | None" = None, error: "Exception | None" = None
    ) -> None:
        self.row, self.error, self.in_transaction = row, error, False

    def cursor(self) -> _StubCursor:
        return _StubCursor(self)

    def rollback(self) -> None:
        self.in_transaction = False


@pytest.mark.parametrize(
    ("conn", "raised"),
    [
        (_StubConn(row=("ab" * 32,)), None),
        (_StubConn(row=None), "not found"),
        (_StubConn(error=RuntimeError("statement timeout")), "statement timeout"),
    ],
    ids=["found", "absent", "failed-read"],
)
def test_get_leaf_hash_ends_its_transaction(conn: _StubConn, raised: "str | None") -> None:
    from novafabric.trust.novaseal.merkle import PostgresMerkleLog

    log = PostgresMerkleLog("postgresql://unused/unused")
    log._conn = conn

    if raised is None:
        assert log.get_leaf_hash(0) == "ab" * 32
    else:
        with pytest.raises(Exception, match=raised):
            log.get_leaf_hash(0)
    assert conn.in_transaction is False
