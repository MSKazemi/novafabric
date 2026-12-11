"""A malformed eval_result.json yields an honest ``n/a`` facet, never a crashed export."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from novafabric.lineage._run_facets import EVAL_FACET_KEY, build_run_facets


def _capsule(tmp_path: Path, eval_text: str | None) -> Path:
    d = tmp_path / "01HXAY7M5JZ8R7K4P9DPBYK2WX"
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_text(yaml.dump({"run_id": "run-1"}), encoding="utf-8")
    if eval_text is not None:
        (d / "eval_result.json").write_text(eval_text, encoding="utf-8")
    return d


def _eval_facet(cap: Path) -> dict:
    return build_run_facets(cap, {"run_id": "run-1"})[EVAL_FACET_KEY]


def test_well_formed_eval_result_is_kept(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, json.dumps({"passed": True, "suite_id": "smoke"}))
    facet = _eval_facet(cap)
    assert facet["verdict"] == "passed"
    assert facet["suite_id"] == "smoke"


@pytest.mark.parametrize("text", ["[]", '"passed"', "null", "42"])
def test_non_object_eval_result_is_na(tmp_path: Path, text: str) -> None:
    facet = _eval_facet(_capsule(tmp_path, text))
    assert facet["verdict"] == "n/a"
    assert "suite_id" not in facet


def test_non_string_suite_id_is_omitted_not_a_validation_error(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, json.dumps({"passed": False, "suite_id": 7}))
    facet = _eval_facet(cap)
    assert facet["verdict"] == "failed"
    assert "suite_id" not in facet


def test_deeply_nested_eval_result_is_na(tmp_path: Path) -> None:
    depth = 200_000
    facet = _eval_facet(_capsule(tmp_path, "[" * depth + "]" * depth))
    assert facet["verdict"] == "n/a"


def test_eval_result_that_is_not_a_regular_file_is_na(tmp_path: Path) -> None:
    # Regression guard (already n/a before the fix). A symlink cannot be tested
    # here: the capsule Merkle root refuses links first.
    cap = _capsule(tmp_path, None)
    (cap / "eval_result.json").mkdir()
    facet = _eval_facet(cap)
    assert facet["verdict"] == "n/a"
    assert "suite_id" not in facet
