"""Slice A1/A4 — apportioned receipts from RAPL samples (ADR-0093 §A1, priority 4).

When ``energy-samples.jsonl`` is present, attribution integrates the node joules
over the run window (wraparound-safe via ``rapl_delta_joules``) and apportions to
each action by *time-share* — each action's wall-clock fraction of the total.
The result is graded ``confidence="apportioned"``, ``attribution_method="time_share"``,
honestly — never ``measured``. With no samples, attribution falls back to the
existing honest ``unavailable`` path (covered by ``test_attribution.py``).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from novafabric.capsule.ulid_util import new_ulid
from novafabric.energy import AttributionMethod, Confidence, MeasurementSource
from novafabric.energy._attribution import (
    _integrate_node_joules,
    attest_capsule,
    attest_capsule_with_samples,
)


def _write_jsonl(path: Path, records: list[dict[str, object]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def _make_capsule_with_samples(
    tmp: Path,
    *,
    start_uj: int,
    end_uj: int,
    durations_ms: tuple[float, float],
) -> tuple[Path, str, list[str], float]:
    run_id = new_ulid()
    (tmp / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    mc1, mc2 = new_ulid(), new_ulid()
    d1, d2 = durations_ms
    _write_jsonl(
        tmp / "model-calls.jsonl",
        [
            {"model_call_id": mc1, "model": "gpt-4", "duration_ms": d1},
            {"model_call_id": mc2, "model": "gpt-4", "duration_ms": d2},
        ],
    )
    # two RAPL snapshots bracketing the run window
    _write_jsonl(
        tmp / "energy-samples.jsonl",
        [
            {"ts": 1000.0, "domains_uj": {"intel-rapl:0": start_uj}, "gap": False},
            {"ts": 1002.0, "domains_uj": {"intel-rapl:0": end_uj}, "gap": False},
        ],
    )
    node_joules = (end_uj - start_uj) / 1_000_000
    return tmp, run_id, [mc1, mc2], node_joules


def test_apportioned_receipts_sum_to_integrated_node_total(tmp_path):
    capsule, run_id, ids, node_joules = _make_capsule_with_samples(
        tmp_path, start_uj=1_000_000, end_uj=4_000_000, durations_ms=(300.0, 100.0)
    )

    receipts = attest_capsule_with_samples(capsule, node_id="n1")

    assert len(receipts) == 2
    assert {r.action_ref.id for r in receipts} == set(ids)

    for r in receipts:
        assert r.confidence is Confidence.APPORTIONED
        assert r.measurement_source is MeasurementSource.RAPL_PKG
        assert r.attribution_method is AttributionMethod.TIME_SHARE
        assert r.run_id == run_id
        assert r.measured_joules is not None
        assert r.attribution_basis  # non-empty explanation
        # forgery guard must pass: a counter must be named
        assert r.consistency_errors() == []

    total = sum(r.measured_joules for r in receipts if r.measured_joules is not None)
    assert math.isclose(total, node_joules, rel_tol=1e-9)

    # time-share: 300/400 vs 100/400 of 3.0 J
    by_id = {r.action_ref.id: r.measured_joules for r in receipts}
    assert math.isclose(by_id[ids[0]], 3.0 * 0.75, rel_tol=1e-9)
    assert math.isclose(by_id[ids[1]], 3.0 * 0.25, rel_tol=1e-9)


def test_equal_split_when_no_durations_present(tmp_path):
    capsule, _, ids, node_joules = _make_capsule_with_samples(
        tmp_path, start_uj=0, end_uj=2_000_000, durations_ms=(0.0, 0.0)
    )
    # rewrite model-calls without any duration/timestamp fields → even split
    _write_jsonl(
        capsule / "model-calls.jsonl",
        [{"model_call_id": ids[0]}, {"model_call_id": ids[1]}],
    )
    receipts = attest_capsule_with_samples(capsule, node_id="n1")
    assert len(receipts) == 2
    for r in receipts:
        assert r.measured_joules is not None
        assert math.isclose(r.measured_joules, node_joules / 2, rel_tol=1e-9)
        assert r.consistency_errors() == []


def test_started_finished_iso_fields_drive_time_share(tmp_path):
    run_id = new_ulid()
    (tmp_path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    a, b = new_ulid(), new_ulid()
    _write_jsonl(
        tmp_path / "tool-calls.jsonl",
        [
            {
                "tool_call_id": a,
                "started": "2026-06-19T00:00:00+00:00",
                "finished": "2026-06-19T00:00:03+00:00",
            },
            {
                "tool_call_id": b,
                "started": "2026-06-19T00:00:00+00:00",
                "finished": "2026-06-19T00:00:01+00:00",
            },
        ],
    )
    _write_jsonl(
        tmp_path / "energy-samples.jsonl",
        [
            {"ts": 1.0, "domains_uj": {"intel-rapl:0": 0}, "gap": False},
            {"ts": 2.0, "domains_uj": {"intel-rapl:0": 4_000_000}, "gap": False},
        ],
    )
    receipts = attest_capsule_with_samples(tmp_path, node_id="n1")
    by_id = {r.action_ref.id: r.measured_joules for r in receipts}
    # 3s vs 1s of 4.0 J → 3.0 / 1.0
    assert math.isclose(by_id[a], 3.0, rel_tol=1e-9)
    assert math.isclose(by_id[b], 1.0, rel_tol=1e-9)


def test_falls_back_to_unavailable_when_no_samples(tmp_path):
    run_id = new_ulid()
    (tmp_path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    mc = new_ulid()
    _write_jsonl(tmp_path / "model-calls.jsonl", [{"model_call_id": mc}])
    # no energy-samples.jsonl present
    receipts = attest_capsule_with_samples(
        tmp_path, rapl_base=tmp_path / "no-rapl", node_id="n1"
    )
    assert len(receipts) == 1
    assert receipts[0].confidence is Confidence.UNKNOWN
    assert receipts[0].measurement_source is MeasurementSource.UNAVAILABLE
    assert receipts[0].measured_joules is None
    assert receipts[0].consistency_errors() == []


def test_all_gap_samples_fall_back_to_unavailable(tmp_path):
    run_id = new_ulid()
    (tmp_path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    mc = new_ulid()
    _write_jsonl(tmp_path / "model-calls.jsonl", [{"model_call_id": mc}])
    # samples exist but are all gap markers → no usable node total
    _write_jsonl(
        tmp_path / "energy-samples.jsonl",
        [
            {"ts": 1.0, "domains_uj": {}, "gap": True},
            {"ts": 2.0, "domains_uj": {}, "gap": True},
        ],
    )
    receipts = attest_capsule_with_samples(
        tmp_path, rapl_base=tmp_path / "no-rapl", node_id="n1"
    )
    assert len(receipts) == 1
    assert receipts[0].confidence is Confidence.UNKNOWN
    assert receipts[0].measurement_source is MeasurementSource.UNAVAILABLE


def test_duration_s_field_drives_time_share(tmp_path):
    run_id = new_ulid()
    (tmp_path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    a, b = new_ulid(), new_ulid()
    _write_jsonl(
        tmp_path / "tool-calls.jsonl",
        [
            {"tool_call_id": a, "duration_s": 3.0},
            {"tool_call_id": b, "duration_s": 1.0},
        ],
    )
    _write_jsonl(
        tmp_path / "energy-samples.jsonl",
        [
            {"ts": 1.0, "domains_uj": {"intel-rapl:0": 0}, "gap": False},
            {"ts": 2.0, "domains_uj": {"intel-rapl:0": 4_000_000}, "gap": False},
        ],
    )
    receipts = attest_capsule_with_samples(tmp_path, node_id="n1")
    by_id = {r.action_ref.id: r.measured_joules for r in receipts}
    assert math.isclose(by_id[a], 3.0, rel_tol=1e-9)
    assert math.isclose(by_id[b], 1.0, rel_tol=1e-9)


def test_dram_only_samples_yield_rapl_dram_source(tmp_path):
    run_id = new_ulid()
    (tmp_path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    mc = new_ulid()
    _write_jsonl(tmp_path / "model-calls.jsonl", [{"model_call_id": mc}])
    _write_jsonl(
        tmp_path / "energy-samples.jsonl",
        [
            {"ts": 1.0, "domains_uj": {"intel-rapl:0:0-dram": 0}, "gap": False},
            {"ts": 2.0, "domains_uj": {"intel-rapl:0:0-dram": 1_000_000}, "gap": False},
        ],
    )
    receipts = attest_capsule_with_samples(tmp_path, node_id="n1")
    assert len(receipts) == 1
    assert receipts[0].measurement_source is MeasurementSource.RAPL_DRAM
    assert receipts[0].consistency_errors() == []


def test_malformed_iso_timestamps_fall_back_to_even_split(tmp_path):
    run_id = new_ulid()
    (tmp_path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    a, b = new_ulid(), new_ulid()
    # unparseable started/finished → wall-clock None for both → even split
    _write_jsonl(
        tmp_path / "tool-calls.jsonl",
        [
            {"tool_call_id": a, "started": "not-a-time", "finished": "also-bad"},
            {"tool_call_id": b, "started": "nope", "finished": "nope"},
        ],
    )
    _write_jsonl(
        tmp_path / "energy-samples.jsonl",
        [
            {"ts": 1.0, "domains_uj": {"intel-rapl:0": 0}, "gap": False},
            {"ts": 2.0, "domains_uj": {"intel-rapl:0": 2_000_000}, "gap": False},
        ],
    )
    receipts = attest_capsule_with_samples(tmp_path, node_id="n1")
    for r in receipts:
        assert r.measured_joules is not None
        assert math.isclose(r.measured_joules, 1.0, rel_tol=1e-9)  # 2.0 J / 2


def test_samples_present_but_no_actions_returns_empty(tmp_path):
    run_id = new_ulid()
    (tmp_path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    # samples but no action streams at all
    _write_jsonl(
        tmp_path / "energy-samples.jsonl",
        [
            {"ts": 1.0, "domains_uj": {"intel-rapl:0": 0}, "gap": False},
            {"ts": 2.0, "domains_uj": {"intel-rapl:0": 1_000}, "gap": False},
        ],
    )
    assert attest_capsule_with_samples(tmp_path, node_id="n1") == []


def test_attest_capsule_dispatches_to_samples_when_present(tmp_path):
    # the public attest_capsule should auto-detect samples and apportion
    capsule, _, ids, node_joules = _make_capsule_with_samples(
        tmp_path, start_uj=0, end_uj=2_000_000, durations_ms=(100.0, 100.0)
    )
    receipts = attest_capsule(capsule, node_id="n1")
    assert all(r.confidence is Confidence.APPORTIONED for r in receipts)
    total = sum(r.measured_joules for r in receipts if r.measured_joules is not None)
    assert math.isclose(total, node_joules, rel_tol=1e-9)


# --- review misc-3-01: wraps are integrated with the real range, pairwise -------

_RANGE = 65_532_610_987  # a real laptop's max_energy_range_uj (~65.5 kJ)


def _node_joules(tmp: Path, samples: list[dict[str, object]]) -> object:
    from novafabric.energy._attribution import _integrate_node_joules

    _write_jsonl(tmp / "energy-samples.jsonl", samples)
    return _integrate_node_joules(tmp)


def _s(ts: float, uj: int, *, with_range: bool = True) -> dict[str, object]:
    record: dict[str, object] = {"ts": ts, "domains_uj": {"intel-rapl:0": uj}, "gap": False}
    if with_range:
        record["max_range_uj"] = {"intel-rapl:0": _RANGE}
    return record


def test_one_wrap_adds_the_domain_range_not_2_pow_63(tmp_path):
    # 65 W for ~2 s across a wrap: the counter goes RANGE-50 J -> 80 J.
    got = _node_joules(tmp_path, [_s(1, _RANGE - 50_000_000), _s(2, 80_000_000)])
    assert got is not None
    joules, _counter = got  # type: ignore[misc]
    assert joules == 130.0


def test_two_wraps_over_a_long_run_are_both_counted(tmp_path):
    third = _RANGE // 3
    samples = [_s(t, (t * third) % _RANGE) for t in range(0, 7)]  # 6 thirds = 2 full ranges
    got = _node_joules(tmp_path, samples)
    assert got is not None
    joules, _counter = got  # type: ignore[misc]
    assert joules == 6 * third / 1_000_000


def test_a_wrap_without_a_recorded_range_gives_no_node_total(tmp_path):
    # Samples written before the range was recorded: a wrap cannot be integrated
    # honestly, so attribution falls back to "unavailable" instead of 9.2 TJ.
    got = _node_joules(
        tmp_path, [_s(1, _RANGE - 50, with_range=False), _s(2, 80, with_range=False)]
    )
    assert got is None


def test_samples_without_a_range_still_integrate_when_nothing_wrapped(tmp_path):
    got = _node_joules(tmp_path, [_s(1, 1_000_000, with_range=False), _s(2, 3_000_000, with_range=False)])
    assert got is not None and got[0] == 2.0  # type: ignore[index]


def _samples_4j(capsule):
    _write_jsonl(
        capsule / "energy-samples.jsonl",
        [
            {"ts": 1.0, "domains_uj": {"intel-rapl:0": 0}, "gap": False},
            {"ts": 2.0, "domains_uj": {"intel-rapl:0": 4_000_000}, "gap": False},
        ],
    )


def test_an_untimed_action_is_not_attributed_zero_joules(tmp_path):
    (tmp_path / "capsule.yaml").write_text(f"run_id: {new_ulid()}\n")
    a, b, c, untimed = (new_ulid() for _ in range(4))
    _write_jsonl(
        tmp_path / "tool-calls.jsonl",
        [
            {"tool_call_id": a, "duration_ms": 300},
            {"tool_call_id": b, "duration_ms": 100},
            {"tool_call_id": c, "duration_ms": 0},  # a recorded zero stays zero
            {"tool_call_id": untimed, "duration_ms": float("inf")},
        ],
    )
    _samples_4j(tmp_path)

    by_id = {r.action_ref.id: r for r in attest_capsule_with_samples(tmp_path, node_id="n1")}

    # the untimed action keeps an even 1/4; the other 3/4 is shared by time
    assert math.isclose(by_id[untimed].measured_joules, 1.0)
    assert "even share" in by_id[untimed].attribution_basis
    assert by_id[untimed].wall_clock_s is None
    assert math.isclose(by_id[a].measured_joules, 2.25)
    assert math.isclose(by_id[b].measured_joules, 0.75)
    assert by_id[c].measured_joules == 0.0


def test_started_at_finished_at_fields_drive_time_share(tmp_path):
    (tmp_path / "capsule.yaml").write_text(f"run_id: {new_ulid()}\n")
    a, b = new_ulid(), new_ulid()
    start = "2026-06-19T00:00:00Z"
    _write_jsonl(
        tmp_path / "tool-calls.jsonl",
        [
            {"tool_call_id": a, "started_at": start, "finished_at": "2026-06-19T00:00:03Z"},
            {"tool_call_id": b, "started_at": start, "finished_at": "2026-06-19T00:00:01Z"},
        ],
    )
    _samples_4j(tmp_path)

    by_id = {r.action_ref.id: r for r in attest_capsule_with_samples(tmp_path, node_id="n1")}

    assert math.isclose(by_id[a].measured_joules, 3.0)
    assert math.isclose(by_id[b].measured_joules, 1.0)


def test_mixed_naive_and_aware_timestamps_count_as_untimed(tmp_path):
    (tmp_path / "capsule.yaml").write_text(f"run_id: {new_ulid()}\n")
    a = new_ulid()
    _write_jsonl(
        tmp_path / "tool-calls.jsonl",
        [
            {
                "tool_call_id": a,
                "started_at": "2026-06-19T00:00:00",
                "finished_at": "2026-06-19T00:00:01Z",
            }
        ],
    )
    _samples_4j(tmp_path)

    (receipt,) = attest_capsule_with_samples(tmp_path, node_id="n1")

    assert receipt.wall_clock_s is None
    assert math.isclose(receipt.measured_joules, 4.0)



@pytest.mark.parametrize(
    ("middle", "last", "joules"),
    [
        ({"a": 1_000_000}, {"a": 2_000_000, "b": 2_000_000}, 4.0),  # bridged
        ({"a": 1_000_000, "b": 1_000_000}, {"a": 2_000_000}, None),  # b lost: no total
    ],
)
def test_a_missing_domain_reading_is_not_counted_as_zero(
    tmp_path, middle, last, joules
) -> None:
    samples = [{"a": 0, "b": 0}, middle, last]
    (tmp_path / "energy-samples.jsonl").write_text(
        "".join(
            json.dumps({"ts": i, "domains_uj": d, "gap": False}) + "\n"
            for i, d in enumerate(samples)
        ),
        encoding="utf-8",
    )
    total = _integrate_node_joules(tmp_path)
    assert (None if total is None else total[0]) == joules
