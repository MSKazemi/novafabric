"""Tests for the ADR-0136 cost/energy budget gate.

Covers the three shipped pieces:

1. ``PolicyResource.budget`` — additive optional field (mirrors the v0.9
   ``regression_report`` precedent).
2. ``budget_block_from_capsule()`` — the recorded rollup assembler
   (ADR-0136 P1): cost from ``nova.cost`` (ADR-0066), energy kWh from
   ``measured_joules`` (ADR-0093), tokens from ``gen_ai.usage.*``.
   Record-only honesty: absent evidence is ``None`` + ``measured=False``,
   never a fabricated zero.
3. ``budget_gate.rego`` — the reference Rego policy (deny over-budget,
   allow under-budget, allow-with-note on absent data), exercised via
   ``opa`` when the binary is available (skipped otherwise; the Rego
   unit suite also runs via ``nova policy test``).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from novafabric.policy import PolicyInput, PolicyResource, PolicySubject, budget_block_from_capsule

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _write_jsonl(path: Path, records: list[Any]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _model_call(
    *,
    cost: dict[str, Any] | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {"model_call_id": "01J8AY7M7QM4YZ2K7N9DPBYK2W"}
    if cost is not None:
        record["nova.cost"] = cost
    if input_tokens is not None:
        record["gen_ai.usage.input_tokens"] = input_tokens
    if output_tokens is not None:
        record["gen_ai.usage.output_tokens"] = output_tokens
    return record


def _energy_receipt(measured_joules: float | None) -> dict[str, Any]:
    return {"receipt_id": "01J8AY7M7QM4YZ2K7N9DPBYK2X", "measured_joules": measured_joules}


# ---------------------------------------------------------------------------
# PolicyResource additive compatibility (mirrors test_regression_policy_gate)
# ---------------------------------------------------------------------------


def test_policy_resource_accepts_budget_block() -> None:
    """PolicyResource accepts a recorded budget rollup in the budget field."""
    resource = PolicyResource(
        kind="asset",
        ref="my-agent@v3",
        budget={
            "total_cost": {"currency": "USD", "amount": 4.12},
            "cost_per_run": {"currency": "USD", "amount": 4.12},
            "energy_kwh": 0.0091,
            "tokens": {"total_tokens": 512340},
            "measured": {"cost": True, "energy": True, "tokens": True},
        },
    )
    assert resource.budget is not None
    assert resource.budget["total_cost"]["amount"] == 4.12
    assert resource.budget["measured"]["energy"] is True


def test_policy_resource_budget_defaults_to_none() -> None:
    """PolicyResource.budget is None when not provided (additive, optional)."""
    resource = PolicyResource(kind="asset", ref="asset-001")
    assert resource.budget is None


def test_policy_input_roundtrip_with_budget() -> None:
    """PolicyInput with a budget block serialises and re-validates."""
    inp = PolicyInput(
        action="promote",
        subject=PolicySubject(user="alice", roles=["admin"]),
        resource=PolicyResource(
            kind="asset",
            ref="my-agent@v3",
            budget={
                "total_cost": {"currency": "USD", "amount": 0.0},
                "cost_per_run": {"currency": "USD", "amount": 0.0},
                "energy_kwh": None,
                "tokens": None,
                "measured": {"cost": True, "energy": False, "tokens": False},
            },
        ),
        context={"deployment_environment": "production"},
    )
    restored = PolicyInput.model_validate_json(inp.model_dump_json())
    assert restored.resource.budget is not None
    assert restored.resource.budget["measured"]["cost"] is True
    assert restored.resource.budget["energy_kwh"] is None


# ---------------------------------------------------------------------------
# budget_block_from_capsule — recorded rollup assembly (ADR-0136 P1)
# ---------------------------------------------------------------------------


def test_rollup_fully_measured_capsule(tmp_path: Path) -> None:
    """Cost, energy, and tokens roll up from recorded evidence."""
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [
            _model_call(
                cost={"currency": "USD", "amount": 1.5}, input_tokens=100, output_tokens=50
            ),
            _model_call(
                cost={"currency": "USD", "amount": 2.5}, input_tokens=200, output_tokens=100
            ),
        ],
    )
    _write_jsonl(
        tmp_path / "energy-receipts.jsonl",
        [_energy_receipt(1800.0), _energy_receipt(1800.0)],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] == {"currency": "USD", "amount": 4.0}
    assert block["cost_per_run"] == {"currency": "USD", "amount": 4.0}
    assert block["energy_kwh"] == pytest.approx(3600.0 / 3.6e6)
    assert block["tokens"] == {"input_tokens": 300, "output_tokens": 150, "total_tokens": 450}
    assert block["measured"] == {"cost": True, "energy": True, "tokens": True}


def test_rollup_empty_capsule_is_unmeasured(tmp_path: Path) -> None:
    """No recorded files => every dimension is None and unmeasured — never zero."""
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["cost_per_run"] is None
    assert block["energy_kwh"] is None
    assert block["tokens"] is None
    assert block["measured"] == {"cost": False, "energy": False, "tokens": False}


def test_rollup_measured_zero_cost_is_distinct_from_unmeasured(tmp_path: Path) -> None:
    """A recorded 0.00 cost (local model) is measured evidence, not 'no data'."""
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [_model_call(cost={"currency": "USD", "amount": 0.0})],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] == {"currency": "USD", "amount": 0.0}
    assert block["measured"]["cost"] is True


def test_rollup_null_cost_amount_is_unmeasured(tmp_path: Path) -> None:
    """nova.cost with amount=null (provider exposes no rates) is not evidence."""
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [_model_call(cost={"currency": "USD", "amount": None}, input_tokens=10, output_tokens=5)],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["measured"]["cost"] is False
    # tokens were still recorded on the same call
    assert block["tokens"] == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    assert block["measured"]["tokens"] is True


def test_rollup_mixed_currencies_never_silently_summed(tmp_path: Path) -> None:
    """Cross-currency rollup is out of scope for v0 — reported as unmeasured."""
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [
            _model_call(cost={"currency": "USD", "amount": 1.0}),
            _model_call(cost={"currency": "EUR", "amount": 1.0}),
        ],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["cost_per_run"] is None
    assert block["measured"]["cost"] is False


def test_rollup_all_null_joules_is_unmeasured(tmp_path: Path) -> None:
    """Receipts with measured_joules=null (ADR-0093) yield no energy evidence."""
    _write_jsonl(
        tmp_path / "energy-receipts.jsonl",
        [_energy_receipt(None), _energy_receipt(None)],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["energy_kwh"] is None
    assert block["measured"]["energy"] is False


def test_rollup_partly_measured_energy_is_unmeasured(tmp_path: Path) -> None:
    """One receipt without a figure makes the sum a lower bound, not the energy."""
    _write_jsonl(
        tmp_path / "energy-receipts.jsonl",
        [_energy_receipt(None), _energy_receipt(7200.0)],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["energy_kwh"] is None
    assert block["measured"]["energy"] is False


def _typed_receipt(joules: float | None, kind: str, confidence: str) -> dict[str, Any]:
    return {
        **_energy_receipt(joules),
        "action_ref": {"kind": kind, "id": "x"},
        "confidence": confidence,
    }


def test_rollup_job_total_is_not_added_to_its_actions(tmp_path: Path) -> None:
    _write_jsonl(
        tmp_path / "energy-receipts.jsonl",
        [
            _typed_receipt(3.6e6, "job_step", "measured"),
            _typed_receipt(3.6e6, "model_call", "apportioned"),
        ],
    )
    assert budget_block_from_capsule(tmp_path)["energy_kwh"] == pytest.approx(1.0)


def test_rollup_unavailable_job_total_leaves_the_actions(tmp_path: Path) -> None:
    _write_jsonl(
        tmp_path / "energy-receipts.jsonl",
        [
            _typed_receipt(None, "job_step", "unknown"),
            _typed_receipt(3.6e6, "model_call", "apportioned"),
        ],
    )
    assert budget_block_from_capsule(tmp_path)["energy_kwh"] == pytest.approx(1.0)


def test_rollup_declared_estimate_is_not_measured_energy(tmp_path: Path) -> None:
    _write_jsonl(
        tmp_path / "energy-receipts.jsonl",
        [_typed_receipt(3.6e6, "model_call", "declared")],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["energy_kwh"] is None
    assert block["measured"]["energy"] is False


@pytest.mark.parametrize(
    "second",
    [{}, {"input_tokens": 7}, {"output_tokens": 7}],
    ids=["neither", "no-output", "no-input"],
)
def test_rollup_partly_counted_tokens_are_unmeasured(
    tmp_path: Path, second: dict[str, int]
) -> None:
    """One logical call without both counts makes the sum a lower bound."""
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [_model_call(input_tokens=10, output_tokens=5), _model_call(**second)],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["tokens"] is None
    assert block["measured"]["tokens"] is False


def test_rollup_skips_blank_lines(tmp_path: Path) -> None:
    """A blank line is not a record: it never changes the rollup."""
    (tmp_path / "model-calls.jsonl").write_text(
        "\n   \n"
        + json.dumps(_model_call(cost={"currency": "USD", "amount": 2.0}))
        + "\n\n",
        encoding="utf-8",
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] == {"currency": "USD", "amount": 2.0}
    assert block["measured"]["cost"] is True


@pytest.mark.parametrize("bad_line", ["not json", "[1, 2]", '{"truncated": ', "42"])
def test_rollup_malformed_line_makes_model_call_dimensions_unmeasured(
    tmp_path: Path, bad_line: str
) -> None:
    """A line that is not a JSON object may have held a cost: the sum is not a total.

    Skipping it used to report the remaining 2.0 as the measured total, which a
    ceiling of 5.0 certified as under budget even if the lost line cost 100.
    """
    (tmp_path / "model-calls.jsonl").write_text(
        bad_line
        + "\n"
        + json.dumps(
            _model_call(cost={"currency": "USD", "amount": 2.0}, input_tokens=3, output_tokens=4)
        )
        + "\n",
        encoding="utf-8",
    )
    _write_jsonl(tmp_path / "energy-receipts.jsonl", [_energy_receipt(3600.0)])
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["cost_per_run"] is None
    assert block["tokens"] is None
    assert block["measured"] == {"cost": False, "energy": True, "tokens": False}
    # The energy stream is intact, so energy is still measured.
    assert block["energy_kwh"] == pytest.approx(3600.0 / 3.6e6)


def test_rollup_malformed_energy_line_makes_only_energy_unmeasured(tmp_path: Path) -> None:
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [_model_call(cost={"currency": "USD", "amount": 1.0}, input_tokens=1, output_tokens=1)],
    )
    (tmp_path / "energy-receipts.jsonl").write_text(
        json.dumps(_energy_receipt(1800.0)) + "\n{oops\n", encoding="utf-8"
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["energy_kwh"] is None
    assert block["measured"] == {"cost": True, "energy": False, "tokens": True}


def test_rollup_non_utf8_stream_does_not_raise(tmp_path: Path) -> None:
    """Undecodable bytes outside a string break the line: unmeasured, no traceback."""
    (tmp_path / "model-calls.jsonl").write_bytes(
        json.dumps(_model_call(cost={"currency": "USD", "amount": 1.0})).encode("utf-8")
        + b"\n\xff\xfe{\n"
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["measured"]["cost"] is False


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "-1.5", "1e400"])
def test_rollup_unusable_cost_amount_is_unmeasured(tmp_path: Path, literal: str) -> None:
    """NaN/Infinity serialise as null in the policy input, and ``null > ceiling`` is
    false in Rego, so they used to pass any ceiling. A negative amount lowered the sum."""
    (tmp_path / "model-calls.jsonl").write_text(
        json.dumps(_model_call(cost={"currency": "USD", "amount": 1.0}))
        + "\n"
        + '{"nova.cost": {"currency": "USD", "amount": '
        + literal
        + "}}\n",
        encoding="utf-8",
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["measured"]["cost"] is False


def test_rollup_huge_integer_cost_amount_is_unmeasured_not_overflow(tmp_path: Path) -> None:
    (tmp_path / "model-calls.jsonl").write_text(
        '{"nova.cost": {"currency": "USD", "amount": 1' + "0" * 400 + "}}\n",
        encoding="utf-8",
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["measured"]["cost"] is False


def test_rollup_sum_overflowing_to_infinity_is_unmeasured(tmp_path: Path) -> None:
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [
            _model_call(cost={"currency": "USD", "amount": 1.5e308}),
            _model_call(cost={"currency": "USD", "amount": 1.5e308}),
        ],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["total_cost"] is None
    assert block["measured"]["cost"] is False


@pytest.mark.parametrize("literal", ["NaN", "-3600.0"])
def test_rollup_unusable_joules_is_unmeasured(tmp_path: Path, literal: str) -> None:
    (tmp_path / "energy-receipts.jsonl").write_text(
        json.dumps(_energy_receipt(7200.0))
        + "\n"
        + '{"receipt_id": "r2", "measured_joules": '
        + literal
        + "}\n",
        encoding="utf-8",
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["energy_kwh"] is None
    assert block["measured"]["energy"] is False


def test_rollup_negative_token_count_is_unmeasured(tmp_path: Path) -> None:
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [
            _model_call(cost={"currency": "USD", "amount": 1.0}, input_tokens=500, output_tokens=10),
            _model_call(
                cost={"currency": "USD", "amount": 0.0}, input_tokens=-400, output_tokens=0
            ),
        ],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["tokens"] is None
    assert block["measured"]["tokens"] is False
    # Cost carries its own evidence and is unaffected.
    assert block["total_cost"] == {"currency": "USD", "amount": 1.0}


def test_rollup_does_not_follow_a_linked_stream(tmp_path: Path) -> None:
    """A planted link reads as no records (unmeasured), like every capsule reader."""
    elsewhere = tmp_path / "elsewhere.jsonl"
    _write_jsonl(elsewhere, [_model_call(cost={"currency": "USD", "amount": 9.0})])
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "model-calls.jsonl").symlink_to(elsewhere)
    block = budget_block_from_capsule(capsule)
    assert block["total_cost"] is None
    assert block["measured"]["cost"] is False


def test_rollup_cost_per_run_is_independent_copy(tmp_path: Path) -> None:
    """cost_per_run equals total_cost for a single-run capsule but never aliases it."""
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [_model_call(cost={"currency": "USD", "amount": 3.0})],
    )
    block = budget_block_from_capsule(tmp_path)
    assert block["cost_per_run"] == block["total_cost"]
    assert block["cost_per_run"] is not block["total_cost"]


def test_rollup_feeds_policy_input(tmp_path: Path) -> None:
    """The assembled block is directly usable as PolicyResource.budget."""
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [_model_call(cost={"currency": "USD", "amount": 1.0}, input_tokens=5, output_tokens=5)],
    )
    inp = PolicyInput(
        action="promote",
        subject=PolicySubject(user="alice"),
        resource=PolicyResource(
            kind="asset", ref="my-agent@v3", budget=budget_block_from_capsule(tmp_path)
        ),
    )
    restored = PolicyInput.model_validate_json(inp.model_dump_json())
    assert restored.resource.budget is not None
    assert restored.resource.budget["total_cost"]["amount"] == 1.0


# ---------------------------------------------------------------------------
# budget_gate.rego — Rego unit suite (requires the opa binary; skipped
# otherwise — the same suite runs via `nova policy test`)
# ---------------------------------------------------------------------------

_OPA_MISSING = shutil.which("opa") is None
_BUNDLE = Path(__file__).parent.parent / "src" / "novafabric" / "policies"


def test_budget_gate_rego_files_exist() -> None:
    """The reference policy and its Rego unit tests ship in the defaults bundle."""
    defaults = _BUNDLE / "novafabric" / "defaults"
    assert (defaults / "budget_gate.rego").is_file()
    assert (defaults / "budget_gate_test.rego").is_file()


@pytest.mark.skipif(_OPA_MISSING, reason="opa binary not on PATH")
def test_budget_gate_rego_unit_suite_passes() -> None:
    """`opa test` on the built-in bundle passes (includes budget_gate_test.rego)."""
    result = subprocess.run(
        ["opa", "test", str(_BUNDLE), "--verbose"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "unpriced",
    [
        pytest.param({"currency": "USD", "amount": None}, id="null-amount"),
        pytest.param({"amount": 1.0}, id="no-currency"),
        pytest.param(None, id="no-cost-block"),
    ],
)
def test_rollup_partly_priced_cost_is_unmeasured(
    tmp_path: Path, unpriced: dict[str, Any] | None
) -> None:
    """A sum over only the priced calls is a lower bound, not the run's cost."""
    second = _model_call(cost=unpriced, input_tokens=1, output_tokens=1)
    second["model_call_id"] = "01J8AY7M7QM4YZ2K7N9DPBYK2Z"
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [
            _model_call(
                cost={"currency": "USD", "amount": 2.0}, input_tokens=1, output_tokens=1
            ),
            second,
        ],
    )

    block = budget_block_from_capsule(tmp_path)

    assert block["total_cost"] is None
    assert block["cost_per_run"] is None
    assert block["measured"]["cost"] is False
    assert block["measured"]["tokens"] is True


def test_rollup_unpriced_transport_copy_does_not_unmeasure_cost(tmp_path: Path) -> None:
    """A wire record of a priced SDK call is not a second, unpriced call (ADR-0305)."""
    wire = _model_call()
    wire["model_call_id"] = "01J8AY7M7QM4YZ2K7N9DPBYK2Z"
    wire["extensions"] = {
        "io.novafabric.record_role": "transport",
        "io.novafabric.logical_call_id": "01J8AY7M7QM4YZ2K7N9DPBYK2W",  # the priced record
    }
    _write_jsonl(
        tmp_path / "model-calls.jsonl",
        [wire, _model_call(cost={"currency": "USD", "amount": 2.0})],
    )

    block = budget_block_from_capsule(tmp_path)

    assert block["total_cost"] == {"currency": "USD", "amount": 2.0}
