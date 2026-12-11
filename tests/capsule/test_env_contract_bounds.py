# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""read_env() refuses contract values the parent/child schema rejects.

A negative rank, a world size below 1, or a NaN/inf/non-positive pending-parent
timeout used to be accepted and written into ``capsule.json``. A NaN timeout is
worse than invalid: ``elapsed < nan`` is False, so the parent was finalised on
the first check, and ``json.dumps`` wrote the non-JSON token ``NaN``.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from novafabric.capsule.env_contract import read_env
from novafabric.capsule.validator import validate_capsule_json
from novafabric.capsule.writer import CapsuleWriter

_CONTRACT_VARS = [
    "NOVAFABRIC_GLOBAL_RUN_ID",
    "NOVAFABRIC_PARENT_RUN_ID",
    "NOVAFABRIC_CAPSULE_DIR",
    "NOVAFABRIC_RANK",
    "NOVAFABRIC_WORLD_SIZE",
    "NOVAFABRIC_DISTRIBUTION_ROLE",
    "NOVAFABRIC_FAIL_MODE",
    "NOVAFABRIC_PENDING_PARENT_TIMEOUT",
    "WORLD_SIZE",
    "SLURM_NTASKS",
    "SLURM_ARRAY_TASK_COUNT",
    "OMPI_COMM_WORLD_SIZE",
    "RAY_WORLD_SIZE",
    "NOVAFABRIC_K8S_JOB_COMPLETIONS",
]


@pytest.fixture(autouse=True)
def _clean_contract_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for var in _CONTRACT_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "spool"))
    monkeypatch.setenv("NOVAFABRIC_GLOBAL_RUN_ID", "01ARZ3NDEKTSV4RRFFQ69G5FAV")


@pytest.mark.parametrize("raw", ["nan", "NaN", "inf", "-inf", "0", "-5"])
def test_unusable_timeout_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_PENDING_PARENT_TIMEOUT", raw)
    cfg = read_env()
    assert cfg.pending_parent_timeout_s == 86400.0
    assert any("NOVAFABRIC_PENDING_PARENT_TIMEOUT" in w for w in cfg.warnings)


def test_positive_timeout_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_PENDING_PARENT_TIMEOUT", "0.5")
    cfg = read_env()
    assert cfg.pending_parent_timeout_s == 0.5
    assert not any("NOVAFABRIC_PENDING_PARENT_TIMEOUT" in w for w in cfg.warnings)


@pytest.mark.parametrize("raw", ["0", "-1", "-32"])
def test_non_positive_world_size_is_ignored(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_WORLD_SIZE", raw)
    cfg = read_env()
    assert cfg.world_size is None
    assert any("NOVAFABRIC_WORLD_SIZE" in w for w in cfg.warnings)


def test_ignored_world_size_falls_through_to_the_scheduler_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVAFABRIC_WORLD_SIZE", "0")
    monkeypatch.setenv("SLURM_NTASKS", "4")
    cfg = read_env()
    assert cfg.world_size == 4


def test_negative_rank_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_RANK", "-1")
    cfg = read_env()
    assert cfg.rank is None
    assert any("NOVAFABRIC_RANK" in w for w in cfg.warnings)


def test_rank_zero_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_RANK", "0")
    cfg = read_env()
    assert cfg.rank == 0
    assert not any("NOVAFABRIC_RANK" in w for w in cfg.warnings)


def test_committed_capsule_is_strict_json_and_schema_valid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVAFABRIC_PENDING_PARENT_TIMEOUT", "nan")
    monkeypatch.setenv("NOVAFABRIC_RANK", "-3")
    monkeypatch.setenv("NOVAFABRIC_WORLD_SIZE", "-2")
    writer = CapsuleWriter.from_env()
    writer.start()
    capsule_dir = writer.commit()

    text = (capsule_dir / "capsule.json").read_text(encoding="utf-8")

    def _no_constants(token: str) -> object:
        raise AssertionError(f"capsule.json holds the non-JSON token {token}")

    data = json.loads(text, parse_constant=_no_constants)
    assert math.isfinite(data["pending_parent_timeout_s"])
    assert data["rank"] is None
    assert data["world_size"] is None
    validate_capsule_json(data)
