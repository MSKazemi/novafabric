# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""CLI: ``nova insurance insurability`` (ADR-0170 P4, NF-390).

Read-only; exit 0 when the classification is recorded, 2 on any input error
(always a clean ``SystemExit``, never a traceback); the in-mission-boundary
line on rich and ``--json`` output; signals from ``--signals`` or, by default,
from the capsule's recorded loss features.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

import novafabric.cli.insurance_insurability as insurability_cli
from novafabric.cli.insurance import MAX_INPUT_BYTES
from novafabric.cli.main import app

runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "risk-transfer"
MAP = FIXTURES / "insurability-map-valid.json"
SIGNALS = FIXTURES / "insurability-signals-valid.json"
BOUNDARY = "never determines, an insurance or legal outcome"
RUN_FAILURE_DIGEST = "sha256:" + "c" * 64


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(insurability_cli, "console", Console(width=200))
    # A bare id must never be looked up in the live capsule store.
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _write_capsule(root: Path, manifest: dict[str, Any]) -> Path:
    d = root / "run_1"
    d.mkdir()
    (d / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return d


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    return _write_capsule(tmp_path, {"run_id": "run_1", "status": "success"})


@pytest.fixture
def capsule_with_features(tmp_path: Path) -> Path:
    return _write_capsule(
        tmp_path,
        {
            "run_id": "run_1",
            "status": "failure",
            "facets": {
                "risk_transfer": {
                    "actuarial": {
                        "loss_features": [
                            {"feature": "guardrail_trip", "kind": "guardrail_trip", "count": 0},
                            {
                                "feature": "run_failure",
                                "kind": "failure_mode",
                                "count": 1,
                                "value_digest": RUN_FAILURE_DIGEST,
                            },
                        ]
                    }
                }
            },
        },
    )


def _args(capsule: Path, *, coverage_map: Path = MAP, signals: Path | None = None) -> list[str]:
    args = ["insurance", "insurability", "--capsule", str(capsule), "--map", str(coverage_map)]
    return args if signals is None else [*args, "--signals", str(signals)]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _ok(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _json(*args: str) -> dict[str, Any]:
    result = runner.invoke(app, [*args, "--json"])
    assert result.exit_code == 0, result.output
    body: dict[str, Any] = json.loads(result.stdout)
    assert BOUNDARY in body["in_mission_boundary"]
    return body


def _refused(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 2, result.output
    # Exit 2 must come from typer.Exit, not from an unhandled exception.
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Traceback" not in result.output
    return result.output


# ── smoke ──────────────────────────────────────────────────────────────────


def test_help_smoke() -> None:
    out = _ok("insurance", "insurability", "--help")
    assert "Usage" in out and "--map" in out and "--signals" in out


def test_group_help_lists_insurability() -> None:
    assert "insurability" in _ok("insurance", "--help")


# ── success ────────────────────────────────────────────────────────────────


def test_declared_signals_rich_output_is_read_only(capsule: Path) -> None:
    before = (capsule / "capsule.yaml").read_bytes()
    out = _flat(
        _ok(
            "insurance",
            "insurability",
            "--capsule",
            str(capsule),
            "--map",
            str(MAP),
            "--signals",
            str(SIGNALS),
        )
    )
    assert "not a coverage decision" in out and BOUNDARY in out
    assert "affirmative" in out and "excluded" in out and "unknown" in out
    assert "signal source: declared" in out
    assert "affirmative=1" in out and "unknown=1" in out
    assert (capsule / "capsule.yaml").read_bytes() == before


def test_json_output(capsule: Path) -> None:
    body = _json(
        "insurance",
        "insurability",
        "--capsule",
        str(capsule),
        "--map",
        str(MAP),
        "--signals",
        str(SIGNALS),
    )
    record = body["insurability"]
    assert record["coverage_map_ref"] == "sha256:" + hashlib.sha256(MAP.read_bytes()).hexdigest()
    classes = {c["signal"]: c["class"] for c in record["classifications"]}
    assert classes == {
        "erroneous_output": "affirmative",
        "generative_ai_output": "excluded",
        "data_poisoning": "unknown",
    }
    unknown = next(c for c in record["classifications"] if c["class"] == "unknown")
    assert "basis_ref" not in unknown and "clause_ref" not in unknown
    assert body["signal_source"] == "declared"
    assert body["class_counts"] == {"affirmative": 1, "silent": 0, "excluded": 1, "unknown": 1}


def test_default_signals_come_from_recorded_loss_features(capsule_with_features: Path) -> None:
    body = _json(*_args(capsule_with_features))
    assert body["signal_source"] == "capsule_loss_features"
    # guardrail_trip has a recorded zero: not a signal. run_failure maps to `silent`.
    (only,) = body["insurability"]["classifications"]
    assert only["signal"] == "run_failure" and only["class"] == "silent"
    assert only["evidence_refs"] == [RUN_FAILURE_DIGEST]


def test_capsule_without_signals_reports_not_recorded(capsule: Path) -> None:
    out = _flat(_ok("insurance", "insurability", "--capsule", str(capsule), "--map", str(MAP)))
    assert "No recorded risk signals" in out and BOUNDARY in out
    body = _json("insurance", "insurability", "--capsule", str(capsule), "--map", str(MAP))
    assert body["insurability"]["classifications"] == []


# ── input errors: exit 2, clean SystemExit ─────────────────────────────────


@pytest.mark.parametrize(
    "fixture",
    [
        "insurability-map-invalid-unknown-class.json",
        "insurability-map-invalid-duplicate.json",
        "insurability-map-invalid-misspelt-key.json",
    ],
)
def test_invalid_map_fixture_is_refused(capsule: Path, fixture: str) -> None:
    out = _refused(
        "insurance",
        "insurability",
        "--capsule",
        str(capsule),
        "--map",
        str(FIXTURES / fixture),
        "--signals",
        str(SIGNALS),
    )
    assert "Invalid insurability input" in _flat(out)


def test_non_json_map_is_refused(capsule: Path, tmp_path: Path) -> None:
    bad = tmp_path / "map.json"
    bad.write_text("{not json", encoding="utf-8")
    out = _refused("insurance", "insurability", "--capsule", str(capsule), "--map", str(bad))
    assert "not valid JSON" in _flat(out)


def test_missing_map_file_is_refused(capsule: Path, tmp_path: Path) -> None:
    _refused(
        "insurance", "insurability", "--capsule", str(capsule), "--map", str(tmp_path / "nope.json")
    )


def test_map_directory_is_refused(capsule: Path, tmp_path: Path) -> None:
    _refused("insurance", "insurability", "--capsule", str(capsule), "--map", str(tmp_path))


def test_oversize_map_is_refused(capsule: Path, tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (MAX_INPUT_BYTES + 1))
    out = _refused("insurance", "insurability", "--capsule", str(capsule), "--map", str(big))
    assert "exceeds" in out


def test_unknown_capsule_is_refused(tmp_path: Path) -> None:
    _refused(
        "insurance",
        "insurability",
        "--capsule",
        str(tmp_path / "no" / "such-capsule"),
        "--map",
        str(MAP),
    )


def test_duplicate_declared_signal_is_refused(capsule: Path, tmp_path: Path) -> None:
    sig = tmp_path / "signals.json"
    sig.write_text(json.dumps([{"signal": "a"}, {"signal": "a"}]), encoding="utf-8")
    out = _refused(*_args(capsule, signals=sig))
    assert "more than once" in _flat(out)


def test_malformed_recorded_loss_feature_is_refused_not_dropped(tmp_path: Path) -> None:
    d = _write_capsule(
        tmp_path,
        {
            "run_id": "run_1",
            "facets": {
                "risk_transfer": {
                    # neither count nor value_digest: an unquantified feature
                    "actuarial": {"loss_features": [{"feature": "x", "kind": "deviation"}]}
                }
            },
        },
    )
    _refused("insurance", "insurability", "--capsule", str(d), "--map", str(MAP))


def test_non_mapping_risk_transfer_facet_is_refused(tmp_path: Path) -> None:
    d = _write_capsule(tmp_path, {"run_id": "run_1", "facets": {"risk_transfer": ["x"]}})
    out = _refused("insurance", "insurability", "--capsule", str(d), "--map", str(MAP))
    assert "not a mapping" in out


def test_rich_markup_in_input_is_printed_literally(capsule: Path, tmp_path: Path) -> None:
    sig = tmp_path / "signals.json"
    sig.write_text(json.dumps([{"signal": "[red]x"}]), encoding="utf-8")
    out = _refused(*_args(capsule, signals=sig))
    assert "[red]x" in out
