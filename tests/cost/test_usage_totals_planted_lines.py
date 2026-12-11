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

"""``usage_totals_from_model_calls`` never raises on a planted ``model-calls.jsonl``.

The capture orchestrator calls it unguarded at finalize, and the recorded
workload can write that file. It caught only ``JSONDecodeError``, so a line with
an integer literal past Python's 4300-digit limit (a bare ``ValueError``) or a
deeply nested line (``RecursionError``) crashed finalize. Huge-but-parseable
counts summed into a total Python then refused to serialise. ``splitlines`` also
cut a valid record at an unescaped U+2028.
"""

from __future__ import annotations

import json
from pathlib import Path

from novafabric.cost.usage_types import sum_usage_totals, usage_totals_from_model_calls

_GOOD = json.dumps({"nova.usage": {"input_tokens": 7, "output_tokens": 3}})


def _write(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "model-calls.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_integer_past_the_digit_limit_is_skipped(tmp_path: Path) -> None:
    planted = '{"nova.usage": {"input_tokens": ' + "9" * 5000 + "}}"
    path = _write(tmp_path, planted, _GOOD)
    assert usage_totals_from_model_calls(path) == {"input_tokens": 7, "output_tokens": 3}


def test_deeply_nested_line_is_skipped(tmp_path: Path) -> None:
    planted = "[" * 200_000 + "]" * 200_000
    path = _write(tmp_path, planted, _GOOD)
    assert usage_totals_from_model_calls(path) == {"input_tokens": 7, "output_tokens": 3}


def test_huge_counts_are_not_summed_into_an_unprintable_total(tmp_path: Path) -> None:
    huge = '{"nova.usage": {"input_tokens": ' + "9" * 4000 + "}}"
    path = _write(tmp_path, *([huge] * 20), _GOOD)
    totals = usage_totals_from_model_calls(path)
    assert totals == {"input_tokens": 7, "output_tokens": 3}
    # The manifest is written with json.dumps; it must stay serialisable.
    json.dumps(totals)


def test_count_at_the_int64_bound_is_kept() -> None:
    """Edge: the largest accepted count still counts; one past it is absent."""
    bound = 2**63 - 1
    assert sum_usage_totals([{"input_tokens": bound}]) == {"input_tokens": bound}
    assert sum_usage_totals([{"input_tokens": bound + 1}]) is None


def test_unescaped_line_separator_inside_a_string_keeps_the_record(tmp_path: Path) -> None:
    record = '{"note": "a b", "nova.usage": {"input_tokens": 5}}'
    path = _write(tmp_path, record)
    assert usage_totals_from_model_calls(path) == {"input_tokens": 5}
