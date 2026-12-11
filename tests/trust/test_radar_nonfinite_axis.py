"""A NaN or infinite guarantee is a ``fail`` axis, never ``ok``.

``min(1.0, float("nan"))`` is ``1.0``, so a NaN ``redaction_coverage`` (``json.loads``
accepts ``NaN``) used to plot as a full axis and let the verdict read ``attested``.
"""

from __future__ import annotations

import json
import math

import pytest

from novafabric.trust.radar import AxisState, RadarVerdict, build_trust_radar

_ALL_OK = {
    "signature_ok": True,
    "timestamp_ok": True,
    "log_integrity_ok": True,
    "redaction_coverage": 1.0,
    "secret_scan_clean": True,
    "policy_pass": True,
    "eval_gate_pass": True,
}


def _axis(radar, key):  # type: ignore[no-untyped-def]
    return next(a for a in radar.axes if a.key == key)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_nonfinite_coverage_is_fail_and_never_attested(bad: float) -> None:
    radar = build_trust_radar({**_ALL_OK, "redaction_coverage": bad})
    axis = _axis(radar, "redaction_coverage")
    assert axis.state is AxisState.fail
    assert axis.value == 0.0
    assert radar.verdict is RadarVerdict.partial


def test_nan_from_a_json_verification_file_is_fail() -> None:
    flags = json.loads(json.dumps({**_ALL_OK, "redaction_coverage": math.nan}))
    assert math.isnan(flags["redaction_coverage"])  # json round-trips NaN
    assert build_trust_radar(flags).verdict is not RadarVerdict.attested


def test_nan_on_a_hard_fail_axis_is_critical() -> None:
    radar = build_trust_radar({**_ALL_OK, "signature_ok": math.nan})
    assert _axis(radar, "signature").state is AxisState.fail
    assert radar.verdict is RadarVerdict.critical


def test_finite_values_unchanged() -> None:
    assert build_trust_radar(_ALL_OK).verdict is RadarVerdict.attested
    radar = build_trust_radar({**_ALL_OK, "redaction_coverage": 0.5})
    assert _axis(radar, "redaction_coverage").state is AxisState.warn
    radar = build_trust_radar({**_ALL_OK, "redaction_coverage": 7})
    assert _axis(radar, "redaction_coverage").state is AxisState.ok  # clamped, as before


def test_radar_with_a_nonfinite_input_still_serializes() -> None:
    radar = build_trust_radar({**_ALL_OK, "redaction_coverage": math.inf})
    dumped = json.loads(radar.model_dump_json())
    assert dumped["verdict"] == "partial"
