"""A capsule delete in a test must not reach a database that the developer's shell names."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest


def test_the_lineage_addresses_are_stripped_and_live_test_names_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location(
        "_root_conftest", Path(__file__).with_name("conftest.py")
    )
    assert spec is not None and spec.loader is not None
    conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conftest)
    stripped = ("NOVA_DSN", "NOVA_JANUSGRAPH_URL", "NOVAFABRIC_PURGE_SHARED_LINEAGE")
    for name in (*stripped, "NOVA_TEST_POSTGRES_DSN"):
        monkeypatch.setenv(name, "x")

    conftest._apply_hermetic_env(monkeypatch, tmp_path)

    assert [name for name in stripped if name in os.environ] == []
    assert os.environ["NOVA_TEST_POSTGRES_DSN"] == "x"
