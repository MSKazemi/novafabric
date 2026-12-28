"""A record may leave out a token count only when ``nova.usage`` shows it was not reported.

``gen_ai.usage.*`` was required without a condition, so an imported call whose source
sent no count was not a valid record, and the only way to make it one was to write a 0
nobody measured. The condition refuses nothing that was valid before.
"""

from __future__ import annotations

import copy
import itertools
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import novafabric

IN_FORCE = Path(novafabric.__file__).parent / "schemas" / "model-call.schema.json"
TARGET = Path(__file__).parents[2] / "schemas" / "model-call.schema.json"
SCALARS = ["gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"]

ABSENT = object()
#: Every combination of the two fields and the block.
COMBINATIONS = list(
    itertools.product(
        (ABSENT, 0, 5),
        (ABSENT, 0, 5),
        (ABSENT, {}, {"input_tokens": 5}, {"input_tokens": 5, "output_tokens": 0}),
    )
)


def _schemas(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """The schema, and the same one with both fields required as they were before."""
    now = json.loads(path.read_text(encoding="utf-8"))
    before = copy.deepcopy(now)
    holder = before if path == TARGET else before["allOf"][0]["else"]
    del holder["allOf"]
    holder["required"] += SCALARS
    return now, before


def _record(path: Path, tokens_in: Any, tokens_out: Any, usage: Any) -> dict[str, Any]:
    record = {
        "schema_version": "1.0.0" if path == TARGET else "0.1.0",
        "semconv_version": "1.30.0",
        "model_call_id": "01HXAY7M5JZ8R7K4P9DPBYK2WX",
        "parent_span_id": "0" * 16,
        "started_at": "2026-12-01T00:00:00Z",
        "finished_at": "2026-12-01T00:00:01Z",
        "duration_ms": 1000,
        "gen_ai.system": "openai",
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "m",
        "gen_ai.response.model": "m",
        "gen_ai.request.messages": [],
        "gen_ai.response.choices": [],
        "status": "success",
        SCALARS[0]: tokens_in,
        SCALARS[1]: tokens_out,
        "nova.usage": usage,
    }
    return {k: v for k, v in record.items() if v is not ABSENT}


def _valid(schema: dict[str, Any], record: dict[str, Any]) -> bool:
    return jsonschema.Draft202012Validator(schema).is_valid(record)


@pytest.mark.parametrize("path", [IN_FORCE, TARGET], ids=["in-force", "v1-target"])
def test_nothing_that_was_valid_is_refused(path: Path) -> None:
    now, before = _schemas(path)
    assert len(COMBINATIONS) == 36
    newly = []
    for combination in COMBINATIONS:
        record = _record(path, *combination)
        # The old rule: valid exactly when both fields are there.
        assert _valid(before, record) == all(name in record for name in SCALARS)
        if _valid(before, record):
            assert _valid(now, record), record
        elif _valid(now, record):
            newly.append(record)
    assert newly
    for record in newly:
        for name in SCALARS:
            # A missing field is one the block is there to call unreported.
            short = name.removeprefix("gen_ai.usage.")
            assert name in record or short not in record["nova.usage"]


@pytest.mark.parametrize("path", [IN_FORCE, TARGET], ids=["in-force", "v1-target"])
@pytest.mark.parametrize(
    ("tokens_in", "tokens_out", "usage", "valid"),
    [
        (ABSENT, ABSENT, {}, True),
        (5, ABSENT, {"input_tokens": 5}, True),
        (ABSENT, ABSENT, ABSENT, False),  # absent without a word is still refused
        (5, ABSENT, ABSENT, False),
        (5, ABSENT, {"input_tokens": 5, "output_tokens": 0}, False),  # stated, so write it
        (None, 5, {"output_tokens": 5}, False),  # null is not a count
    ],
)
def test_a_count_may_be_absent_only_when_the_block_shows_it(
    path: Path, tokens_in: Any, tokens_out: Any, usage: Any, valid: bool
) -> None:
    now, _ = _schemas(path)
    assert _valid(now, _record(path, tokens_in, tokens_out, usage)) is valid


def test_the_dashboard_has_the_schema_in_force() -> None:
    copied = Path(__file__).parents[2] / "ui/dashboard/src/data/schemas/model-call.schema.json"
    assert json.loads(copied.read_text(encoding="utf-8")) == json.loads(
        IN_FORCE.read_text(encoding="utf-8")
    )
