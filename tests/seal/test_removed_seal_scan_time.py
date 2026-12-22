"""The removed-seal check's log scan on a 100,000-entry log, measured.

``run_entries`` parses every stored entry to find the ones with the capsule's run_id, so
its cost grows with the log. The bound is one second: a verify or a route request that
takes longer than that is the signal to index the lookup.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from novafabric.trust.novaseal.merkle import MerkleLog

ENTRIES = 100_000
BOUND_SECONDS = 1.0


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


def test_run_lookup_on_a_100k_entry_log_is_under_a_second(tmp_path: Path) -> None:
    db = tmp_path / "merkle.db"
    MerkleLog(db).close()  # creates the schema
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO leaves (leaf_index, leaf_hash, entry_json) VALUES (?, ?, ?)",
        ((n, f"{n:064x}", _entry(n)) for n in range(ENTRIES)),
    )
    conn.commit()
    conn.close()

    log = MerkleLog(db, read_only=True)
    try:
        timings: dict[str, float] = {}
        for label, run_id in (("present-last", f"run-{ENTRIES - 1:06d}"), ("absent", "run-none")):
            start = time.perf_counter()
            found = log.run_entries(run_id)
            timings[label] = time.perf_counter() - start
            assert len(found) == (1 if label == "present-last" else 0)
    finally:
        log.close()

    print(
        f"\nrun_entries on {ENTRIES} entries: "
        + ", ".join(f"{k} {v:.3f}s" for k, v in timings.items())
    )
    worst = max(timings.values())
    assert worst < BOUND_SECONDS, f"log scan took {worst:.3f}s on {ENTRIES} entries"
