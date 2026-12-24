"""``scripts/otlp_corpus_report.py`` reports what ran, and never a pass it did not see."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "otlp_corpus_report.py"

JUNIT = """<testsuites><testsuite name="pytest">
  <testcase classname="tests.otel.test_a" name="test_ok"/>
  <testcase classname="tests.otel.test_a" name="test_limit_repeated"/>
  <testcase classname="tests.otel.test_a" name="test_skip"><skipped message="no pb"/></testcase>
  {extra}
</testsuite></testsuites>"""
FAILED = '<testcase classname="tests.otel.test_b" name="test_bad"><failure message="x"/></testcase>'
ERROR = '<testcase classname="" name="tests.otel.test_c"><error message="import"/></testcase>'


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("otlp_corpus_report", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses looks the module up
    spec.loader.exec_module(module)
    return module


def _render(script: ModuleType, tmp_path: Path, extra: str = "", **changes: Any) -> tuple[str, bool]:
    junit = tmp_path / "junit.xml"
    junit.write_text(JUNIT.format(extra=extra))
    given: dict[str, Any] = {
        "commit": "c" * 40, "changed": 0, "corpus": (2, "a" * 64), "runner": (1, "b" * 64),
        "outcome": script.read_outcome(junit), "pytest_exit": 0, "when": "2027-01-02T00:00:00Z",
        **changes,
    }
    text, ok = script.render(**given)
    return text, ok


def test_a_clean_run_states_hash_counts_and_commit(script: ModuleType, tmp_path: Path) -> None:
    text, ok = _render(script, tmp_path)
    assert ok
    for part in (
        "| Result | PASS |", "c" * 40, f"2 files, sha256 `{'a' * 64}`", "| Cases run | 2 |",
        "| Failures | 0 |", "| Skipped (not run) | 1 |", "(`test_limit_*`) | 1 |",
    ):
        assert part in text


@pytest.mark.parametrize("extra", [FAILED, ERROR])
def test_a_failure_is_counted_and_named(script: ModuleType, tmp_path: Path, extra: str) -> None:
    text, ok = _render(script, tmp_path, extra, pytest_exit=1)
    assert not ok
    assert "| Failures | 1 |" in text and "NOT A PASS" in text
    assert "test_bad" in text or "test_c" in text


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"outcome": None, "pytest_exit": 4}, "not counted"),
        ({"pytest_exit": 2}, "did not finish (exit 2)"),
        ({"changed": 3}, "3 tracked file(s) differ"),
    ],
)
def test_a_run_that_proves_nothing_is_not_a_pass(
    script: ModuleType, tmp_path: Path, changes: dict[str, Any], said: str
) -> None:
    text, ok = _render(script, tmp_path, **changes)
    assert not ok
    assert said in text and "NOT A PASS" in text


def test_a_run_of_only_skipped_cases_is_not_a_pass(script: ModuleType, tmp_path: Path) -> None:
    text, ok = _render(script, tmp_path, outcome=script.Outcome(cases=3, skipped=3))
    assert not ok and "| Cases run | 0 |" in text


def test_the_hash_is_that_of_the_sha256sum_lines(script: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "a").write_bytes(b"1")
    (tmp_path / "b").write_bytes(b"2")
    lines = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in (("a", b"1"), ("b", b"2")))
    found = script.tree_hash(tmp_path, ["a", "b"])
    assert found == hashlib.sha256(lines.encode()).hexdigest()
    (tmp_path / "b").write_bytes(b"3")
    assert script.tree_hash(tmp_path, ["a", "b"]) != found


def test_the_corpus_and_its_tests_are_found(script: ModuleType) -> None:
    corpus, runner = script.tracked(script.CORPUS), script.tracked(script.RUNNER)
    assert "tests/fixtures/otlp/synthetic-agent/trace.json" in corpus
    assert "tests/otel/test_nemo_relay_interop.py" in runner
    assert "tests/serve/test_otlp_ingest_endpoint.py" in runner
