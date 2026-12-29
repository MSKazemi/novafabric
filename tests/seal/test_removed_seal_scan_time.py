"""The removed-seal check's log scan on a 100,000-entry log, measured.

``run_entries`` parses every stored entry to find the ones with the capsule's run_id, so
its cost grows with the log. The yardstick is reading and parsing the same rows and
nothing else, timed in the same process in alternating rounds, so the speed of the
machine cancels out. Two bounds, both relative to it:

- CPU time, the fastest round of each: the lookup may take 1.5 times the yardstick's.
  Load changes CPU time far less than elapsed time. Over the bound, index the lookup.
- Waiting (elapsed less CPU time), for a lookup that sleeps or waits for a lock: the
  round in which it waited least may exceed the yardstick's median wait by 0.25 s.
"""

from __future__ import annotations

import functools
import json
import sqlite3
import statistics
import time
from collections.abc import Callable
from pathlib import Path

from novafabric.trust.novaseal.merkle import MerkleLog

ENTRIES = 100_000
ROUNDS = 9
BOUND_RATIO = 1.5
EXTRA_WAIT_SECONDS = 0.25


def _entry(n: int) -> str:
    return json.dumps(
        {
            "capsule_id": f"{n:064x}",
            "keyid": f"sha256:{n:064x}",
            "has_tsr": False,
            "run_id": f"run-{n:06d}",
            "evidence_sha256": [f"sha256:{n:064x}", f"sha256:{n + 1:064x}"],
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _measure(work: Callable[[], object]) -> tuple[float, float]:
    """The CPU seconds *work* took, and the seconds it was not running."""
    wall, cpu = time.perf_counter(), time.thread_time()
    work()
    cpu = time.thread_time() - cpu
    return cpu, time.perf_counter() - wall - cpu


def test_run_lookup_on_a_100k_entry_log_costs_little_more_than_reading_it(
    tmp_path: Path,
) -> None:
    db = tmp_path / "merkle.db"
    MerkleLog(db).close()  # creates the schema
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO leaves (leaf_index, leaf_hash, entry_json) VALUES (?, ?, ?)",
        ((n, f"{n:064x}", _entry(n)) for n in range(ENTRIES)),
    )
    conn.commit()

    def read_and_parse() -> None:  # the least a lookup that parses every entry can do
        for (body,) in conn.execute("SELECT entry_json FROM leaves"):
            json.loads(body)

    log = MerkleLog(db, read_only=True)

    def look_up(run_id: str, count: int) -> None:
        assert len(log.run_entries(run_id)) == count

    lookups = {"present-last": (f"run-{ENTRIES - 1:06d}", 1), "absent": ("run-none", 0)}
    yardstick: list[tuple[float, float]] = []
    timings: dict[str, list[tuple[float, float]]] = {label: [] for label in lookups}
    try:
        for _ in range(ROUNDS):
            yardstick.append(_measure(read_and_parse))
            for label, expected in lookups.items():
                timings[label].append(_measure(functools.partial(look_up, *expected)))
    finally:
        log.close()
        conn.close()

    base = min(cpu for cpu, _ in yardstick)
    ratios = {label: min(cpu for cpu, _ in runs) / base for label, runs in timings.items()}
    waits = {label: min(wait for _, wait in runs) for label, runs in timings.items()}
    base_wait = statistics.median(wait for _, wait in yardstick)
    measured = f"a bare read and parse {base:.3f}s CPU, {base_wait:.3f}s waiting; " + ", ".join(
        f"{label} {ratios[label]:.2f}x the CPU, {waits[label]:.3f}s waiting" for label in lookups
    )
    print(f"\nrun_entries on {ENTRIES} entries: {measured}")
    assert max(ratios.values()) < BOUND_RATIO, f"log scan got slower: {measured}"
    assert max(waits.values()) < base_wait + EXTRA_WAIT_SECONDS, f"log scan waits: {measured}"
