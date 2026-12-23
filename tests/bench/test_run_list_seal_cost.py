"""What a run list pays to tell a removed seal from a never-sealed capsule.

Unsealed capsules on a host with a NovaSeal log: ``flag`` of one default page is what
``/api/runs`` adds, ``count`` of every capsule is what a summed answer adds. Gated behind
``NOVA_SEAL_LIST_BENCH=1``; run with ``-s`` to see the table.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric.serve.seal_listing import SealListing
from novafabric.trust.novaseal.merkle import MerkleLog

pytestmark = pytest.mark.skipif(
    os.environ.get("NOVA_SEAL_LIST_BENCH") != "1",
    reason="benchmark — set NOVA_SEAL_LIST_BENCH=1",
)

CAPSULES = (100, 1000, 10_000)
LOG_SIZES = (1000, 100_000)
PAGE = 100
#: A measurement estimated above this is extrapolated from a sample instead of run.
BUDGET_S = 60.0


def _entry(i: int) -> dict[str, object]:
    digests = {f"stream-{k}.jsonl": f"sha256:{i * 8 + k:064x}" for k in range(4)}
    return {
        "run_id": f"sealed-{i:07d}",
        "evidence_sha256": digests,
        "manifest_sha256": f"sha256:{i:064x}",
        "signed_at": "2026-12-01T00:00:00Z",
    }


def _seed_log(path: Path, n: int) -> None:
    """A real log schema; rows inserted directly, as ``append`` rehashes the whole tree."""
    log = MerkleLog(path)
    log.append(_entry(0))
    log.close()
    con = sqlite3.connect(path)
    with con:
        con.executemany(
            "INSERT INTO leaves (leaf_index, leaf_hash, entry_json) VALUES (?, ?, ?)",
            (
                (i, f"{i:064x}", json.dumps(_entry(i), sort_keys=True, separators=(",", ":")))
                for i in range(1, n)
            ),
        )
    con.close()


def _seed_capsules(root: Path, n: int) -> list[Path]:
    found = []
    for i in range(n):
        capsule = root / f"run-{i:07d}"
        capsule.mkdir(parents=True)
        lines = [f"run_id: run-{i:07d}", "status: success", "command: [python, train.py]"]
        lines += [f"field_{k}: value-{k}" for k in range(30)]
        lines += ["evidence_digests:"]
        lines += [f"  stream-{k}.jsonl: {{sha256: 'sha256:{k:064x}'}}" for k in range(4)]
        (capsule / "capsule.yaml").write_text("\n".join(lines) + "\n")
        (capsule / "events.jsonl").write_text("{}\n")
        found.append(capsule)
    return found


def _ms(call: Callable[[], object]) -> float:
    t0 = time.perf_counter()
    call()
    return (time.perf_counter() - t0) * 1000


@pytest.mark.timeout(3000)
def test_run_list_seal_cost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    capsules = _seed_capsules(tmp_path / "capsules", max(CAPSULES))

    def rows(paths: list[Path]) -> list[dict[str, object]]:
        return [{"capsule_path": str(p), "unsealed": True} for p in paths]

    for size in LOG_SIZES:
        log = home / f"log-{size}.db"
        _seed_log(log, size)
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(log))
        # To decide what is too slow to run in full. Two sample sizes separate what an
        # answer pays once from what it pays for each row.
        SealListing().flag(rows(capsules[:3]))
        few = _ms(lambda: SealListing().flag(rows(capsules[:5])))
        many = _ms(lambda: SealListing().flag(rows(capsules[:25])))
        per_row = max(many - few, 0.0) / 20
        once = max(few - 5 * per_row, 0.0)
        for n in CAPSULES:
            for name, k, call in (
                ("page", min(n, PAGE), lambda p: SealListing().flag(rows(p))),
                ("count", n, lambda p: SealListing().count(str(c) for c in p)),
            ):
                if (once + per_row * k) / 1000 > BUDGET_S:
                    value, note = once + per_row * k, "extrapolated"
                else:
                    samples = [_ms(lambda: call(capsules[:k]))]
                    while len(samples) < 3 and sum(samples) < 10_000:
                        samples.append(_ms(lambda: call(capsules[:k])))
                    value, note = sorted(samples)[len(samples) // 2], "measured"
                print(f"BENCH log={size} capsules={n} {name} ms={value:.1f} {note}", flush=True)
