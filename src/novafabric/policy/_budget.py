"""Recorded budget rollup for the cost/energy budget gate (ADR-0136 P1).

Assembles the ``resource.budget`` block of the promotion policy input from a
captured capsule's **already-recorded** evidence — never an estimate, never a
running workload:

- **cost** — ``nova.cost`` blocks on ``model-calls.jsonl`` records (ADR-0066);
- **energy** — ``measured_joules`` on ``energy-receipts.jsonl`` records
  (ADR-0093), rolled up to kWh. A job or run total already contains the
  per-action shares, so when one is recorded from a counter only that level is
  summed. A ``declared`` estimate is not a measurement and leaves energy
  unmeasured;
- **tokens** — ``gen_ai.usage.input_tokens`` / ``gen_ai.usage.output_tokens``
  on ``model-calls.jsonl`` records; ``total_tokens`` also counts Anthropic cache
  reads and writes, and a larger provider total in ``nova.usage``. A ``0``/``0``
  pair with no ``nova.usage`` counts is "no usage sent", and a cut stream's counts
  are partial (:func:`~novafabric.cost.pricing_catalog.usage_incomplete`); both
  leave tokens unmeasured.

Record-only honesty (ADR-0136 D3): a dimension with no recorded evidence is
``None`` with ``measured.<dim> = False`` — **never a fabricated zero**. A
recorded ``0.00`` cost (e.g. a local Ollama run) is measured evidence and is
kept as such. Mixed recorded currencies are never silently summed
(cross-currency normalization is out of scope for v0): the cost dimension is
then reported unmeasured. Any dimension is also unmeasured when it is only
partly recorded, because the sum is then a lower bound: a logical call with no
recorded amount or currency (cost) or without both token counts (tokens), or an
energy receipt with no figure.

Evidence that is present but unusable is not skipped either. A ceiling gate
compares the sum against a maximum, so a dropped record makes the sum smaller
and reads as *under budget*. A stream with a non-blank line that is not a JSON
object, or a recorded quantity that is negative, NaN, infinite or out of float
range, therefore makes the dimensions read from it unmeasured: the total cannot
be certified. (``NaN``/``Infinity`` also serialise as ``null`` in the policy
input, and ``null > ceiling`` is false in Rego.) Streams are opened without
following a link, like every other capsule reader.

The returned block is the spec shape defined in ``the private design/spec/budget-gate-v0.md``
and is consumed by the reference policy
``policies/novafabric/defaults/budget_gate.rego``.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import read_capsule_member_or_none
from novafabric._lines import split_lines
from novafabric.capture.record_roles import logical_model_calls
from novafabric.cost.pricing_catalog import usage_incomplete

MODEL_CALLS_FILE = "model-calls.jsonl"
ENERGY_RECEIPTS_FILE = "energy-receipts.jsonl"

_JOULES_PER_KWH = 3.6e6

#: receipt kinds that total a whole job or run, widest first
_TOTAL_KINDS = ("run", "job_step")


class _UnusableQuantityError(ValueError):
    """A recorded number that cannot be summed: negative, NaN, infinite or out of range."""


def _read_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool]:
    """``(objects, complete)`` from a capsule JSONL stream.

    Opened without following a link: a planted link, a FIFO or an unreadable
    file reads as no records (so the dimension is unmeasured), as does an
    absent stream. *complete* is False when a non-blank line is not a JSON
    object. Such a line may have held a quantity, so a sum without it is not a
    total and must not be reported as measured.
    """
    try:
        text = read_capsule_member_or_none(path, operation="the budget rollup")
    except OSError:
        return [], False
    if text is None:
        return [], True
    records: list[dict[str, Any]] = []
    complete = True
    for line in split_lines(text):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except (ValueError, RecursionError):
            complete = False
            continue
        if isinstance(obj, dict):
            records.append(obj)
        else:
            complete = False
    return records, complete


def _number(value: Any) -> float | None:
    """*value* as a float when it is a real number (bools excluded), else ``None``.

    Raises:
        _UnusableQuantityError: *value* is a number but negative, NaN, infinite
            or too large for a float. It is not evidence that can be summed, and
            dropping it would understate the total.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        raise _UnusableQuantityError(f"recorded quantity out of range: {value!r:.40}") from None
    if not math.isfinite(number) or number < 0:
        raise _UnusableQuantityError(
            f"recorded quantity is not a finite non-negative number: {number!r}"
        )
    return number


def _rollup_cost(model_calls: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, bool]:
    """Sum recorded ``nova.cost`` amounts; ``(None, False)`` unless every call is priced."""
    amounts: list[float] = []
    currencies: set[str] = set()
    for record in model_calls:
        cost = record.get("nova.cost")
        if not isinstance(cost, dict):
            return None, False  # an unpriced call: the rest is a lower bound, not the cost
        try:
            amount = _number(cost.get("amount"))
        except _UnusableQuantityError:
            return None, False
        currency = cost.get("currency")
        if amount is None or not isinstance(currency, str) or not currency:
            return None, False  # amount=null ⇒ provider exposed no rates ⇒ unpriced
        amounts.append(amount)
        currencies.add(currency)
    if not amounts:
        return None, False
    if len(currencies) > 1:
        # Cross-currency rollup is out of scope for v0 (ADR-0136): never
        # silently sum across currencies — report the dimension unmeasured.
        return None, False
    total = sum(amounts)
    if not math.isfinite(total):
        return None, False
    return {"currency": next(iter(currencies)), "amount": total}, True


def _receipt_kind(receipt: dict[str, Any]) -> Any:
    ref = receipt.get("action_ref")
    return ref.get("kind") if isinstance(ref, dict) else None


def _is_estimate(receipt: dict[str, Any]) -> bool:
    """True when the receipt says its figure was not read from a counter."""
    return receipt.get("confidence") in ("declared", "unknown") or str(
        receipt.get("measurement_source", "")
    ).startswith("declared_")


def _non_overlapping(receipts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The receipts whose figures add up without counting a joule twice.

    A run total contains its job steps, and a job total contains its actions.
    A total with no counter figure (``unavailable``, or an estimate) does not
    stand in for the actions under it.
    """
    for kind in _TOTAL_KINDS:
        level = [r for r in receipts if _receipt_kind(r) == kind]
        if any(r.get("measured_joules") is not None and not _is_estimate(r) for r in level):
            return level
    actions = [r for r in receipts if _receipt_kind(r) not in _TOTAL_KINDS]
    return actions or receipts


def _rollup_energy(receipts: list[dict[str, Any]]) -> tuple[float | None, bool]:
    """Sum ``measured_joules`` to kWh over :func:`_non_overlapping` receipts.

    ``(None, False)`` unless each of them has a figure read from a counter.
    """
    joules: list[float] = []
    for receipt in _non_overlapping(receipts):
        try:
            value = _number(receipt.get("measured_joules"))
        except _UnusableQuantityError:
            return None, False
        if value is None or _is_estimate(receipt):
            return None, False  # no measurement for this action: not a measured total
        joules.append(value)
    if not joules:
        return None, False
    total = sum(joules)
    if not math.isfinite(total):
        return None, False
    return total / _JOULES_PER_KWH, True


def _call_total_tokens(record: dict[str, Any], scalars: int) -> int:
    """One call's tokens, including those reported outside the two scalars.

    Anthropic counts cache reads and writes outside ``input_tokens``; a
    provider total (Gemini's includes thinking tokens) can exceed the scalars.
    """
    block = record.get("nova.usage")
    if not isinstance(block, dict):
        return scalars

    def count(name: str) -> int:
        value = block.get(name)
        return value if type(value) is int and value >= 0 else 0

    if record.get("gen_ai.system") == "anthropic":
        scalars += count("cached_tokens") + count("cache_write_tokens")
    return max(scalars, count("total_tokens"))


def _rollup_tokens(model_calls: list[dict[str, Any]]) -> tuple[dict[str, int] | None, bool]:
    """Sum ``gen_ai.usage.*``; ``(None, False)`` unless every call records both counts."""
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    for record in model_calls:
        counts = [
            value
            for key in ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens")
            if isinstance(value := record.get(key), int)
            and not isinstance(value, bool)
            and value >= 0
        ]
        if len(counts) != 2 or usage_incomplete(record):
            return None, False  # not recorded, or not a count: the sum would understate
        input_tokens += counts[0]
        output_tokens += counts[1]
        total_tokens += _call_total_tokens(record, counts[0] + counts[1])
    if not model_calls:
        return None, False
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }, True


def budget_block_from_capsule(capsule_dir: Path) -> dict[str, Any]:
    """Assemble the recorded ``budget`` rollup block for the policy input.

    Reads a captured capsule directory and returns the ADR-0136 ``budget``
    block (see ``the private design/spec/budget-gate-v0.md``)::

        {
          "total_cost":   {"currency": ..., "amount": ...} | None,
          "cost_per_run": {"currency": ..., "amount": ...} | None,
          "energy_kwh":   float | None,
          "tokens":       {"input_tokens", "output_tokens", "total_tokens"} | None,
          "measured":     {"cost": bool, "energy": bool, "tokens": bool},
        }

    For a single-run capsule ``cost_per_run`` equals ``total_cost`` (per the
    v0 spec); the value is an independent copy, never an alias.

    A stream holding a line that is not a JSON object leaves the dimensions read
    from it (cost and tokens from ``model-calls.jsonl``, energy from
    ``energy-receipts.jsonl``) ``None`` and unmeasured, as does an unusable
    recorded quantity; see the module docstring. Never raises on capsule content.
    """
    calls, calls_complete = _read_jsonl(capsule_dir / MODEL_CALLS_FILE)
    receipts, receipts_complete = _read_jsonl(capsule_dir / ENERGY_RECEIPTS_FILE)
    # ADR-0305: roll up logical calls only (transport records are wire copies).
    model_calls = logical_model_calls(calls)

    total_cost: dict[str, Any] | None = None
    cost_measured = False
    tokens: dict[str, int] | None = None
    tokens_measured = False
    if calls_complete:
        total_cost, cost_measured = _rollup_cost(model_calls)
        tokens, tokens_measured = _rollup_tokens(model_calls)
    energy_kwh: float | None = None
    energy_measured = False
    if receipts_complete:
        energy_kwh, energy_measured = _rollup_energy(receipts)

    return {
        "total_cost": total_cost,
        "cost_per_run": dict(total_cost) if total_cost is not None else None,
        "energy_kwh": energy_kwh,
        "tokens": tokens,
        "measured": {
            "cost": cost_measured,
            "energy": energy_measured,
            "tokens": tokens_measured,
        },
    }
