"""The stored-form hash fallback is bounded and does not accept renamed config keys."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.registry.prompts import (
    PromptIntegrityError,
    register_prompt_version,
    require_content_hash,
)
from novafabric.spec.prompt_asset import compute_content_hash


def _record(config: Any, content_hash: str, template: str = "t") -> dict[str, Any]:
    return {
        "prompt_id": "p", "version": 1, "template": template, "variables": [],
        "config": config, "content_hash": content_hash,
    }


def test_a_mismatched_large_row_is_refused_quickly() -> None:
    record = _record({"k": [None] * 50}, "sha256:0", template="x" * 200_000)
    start = time.perf_counter()
    with pytest.raises(PromptIntegrityError):
        require_content_hash(record)
    assert time.perf_counter() - start < 1.0


def test_a_large_row_with_stored_non_finite_and_int_keys_is_still_served() -> None:
    template = "x" * 2_000_000
    hashed = compute_content_hash(template, [], {"k": {5: "a"}})
    require_content_hash(_record({"k": {"5": "a"}}, hashed, template))
    nan = compute_content_hash(template, [], {"n": None})  # body released code hashed
    require_content_hash(_record({"n": None}, nan, template))


def test_a_config_key_renamed_from_null_to_none_is_refused() -> None:
    hashed = compute_content_hash("t", [], {"null": 1})
    with pytest.raises(PromptIntegrityError):
        require_content_hash(_record({"None": 1}, hashed))


@pytest.mark.parametrize("depth", [3_000, 100_000])
def test_a_deeply_nested_config_is_a_named_error(depth: int, tmp_path: Path) -> None:
    nested: Any = 1
    for _ in range(depth):
        nested = [nested]
    with pytest.raises(PromptIntegrityError):
        require_content_hash(_record({"k": nested}, "sha256:0"))
    with pytest.raises(ValueError):
        register_prompt_version("p", "t", config={"k": nested}, db_path=tmp_path / "r.db")


def test_a_row_whose_stored_json_is_too_deep_is_a_named_error(tmp_path: Path) -> None:
    from novafabric.registry.prompts import get_prompt_version
    from novafabric.registry.store import get_connection

    db = tmp_path / "r.db"
    register_prompt_version("p", "t", db_path=db)
    conn = get_connection(db)
    conn.execute("UPDATE assets SET spec_json = ?", ("[" * 200_000 + "]" * 200_000,))
    conn.commit()
    conn.close()
    with pytest.raises(PromptIntegrityError):
        get_prompt_version("p", db_path=db)


@pytest.mark.parametrize("number", [float("nan"), float("-inf")])
@pytest.mark.parametrize("size", [3_000, 2_000_000])
def test_a_row_whose_nulls_were_all_one_non_finite_number_is_served(
    size: int, number: float
) -> None:
    template = "x" * size
    body = json.dumps(  # what releases before 0.112.0 hashed
        {"template": template, "variables": [], "config": {f"k{n}": number for n in range(6)}},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode()
    stored = _record(
        {f"k{n}": None for n in range(6)},
        f"sha256:{hashlib.sha256(body).hexdigest()}", template,
    )
    require_content_hash(stored)
