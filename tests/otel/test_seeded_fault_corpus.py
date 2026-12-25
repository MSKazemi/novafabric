"""The seeded fault corpus of the OTLP import: damaged and hostile exports, verdicts by hand.

``tests/fixtures/otlp_seeded_faults/manifest.json`` holds each input and what the capsule
must say; ``scripts/otlp_seeded_corpus.py`` imports them. A case with a ``limit`` is one
the importer cannot decide: its expectation stays what is true, and the test is a strict
expected failure with the reason.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import socket
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "otlp_seeded_corpus.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("otlp_seeded_corpus", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


corpus = _load()
MANIFEST: dict[str, Any] = json.loads(corpus.MANIFEST.read_text(encoding="utf-8"))
CASES: dict[str, dict[str, Any]] = {case["id"]: case for case in MANIFEST["cases"]}


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            case,
            id=case["id"],
            marks=[pytest.mark.xfail(strict=True, reason=case["limit"])] if "limit" in case else [],
        )
        for case in MANIFEST["cases"]
    ],
)
def test_the_case_reads_as_the_manifest_says(case: dict[str, Any], tmp_path: Path) -> None:
    with corpus.sandbox(tmp_path) as root:
        outcome = corpus.run_case(case, root)
    assert outcome["mismatches"] == []


def test_the_report_counts_only_the_known_limits_as_falsely_successful() -> None:
    report = corpus.run(MANIFEST)

    limits = sorted(case["id"] for case in MANIFEST["cases"] if "limit" in case)
    assert report["summary"]["failures"] == 0
    assert sorted(c["id"] for c in report["cases"] if c["falsely_successful"]) == limits
    assert report["summary"]["known_limits"] == len(limits)


def test_two_runs_give_the_same_report() -> None:
    assert corpus.run(MANIFEST) == corpus.run(MANIFEST)


def test_a_wrong_verdict_is_a_failure_and_so_is_a_limit_that_is_gone() -> None:
    wrong = copy.deepcopy(CASES["clock-span-without-a-start"])
    wrong["expected"]["status"] = "partial"
    stale = copy.deepcopy(CASES["clock-span-without-a-start"])
    stale["limit"] = "no longer true"
    changed = {**MANIFEST, "cases": [wrong, stale], "released_implementations": []}

    report = corpus.run(changed)

    assert [c["result"] for c in report["cases"]] == ["FAIL", "FAIL"]
    assert report["cases"][0]["falsely_successful"] is True
    assert report["summary"]["failures"] == 2


def test_a_change_to_an_existing_file_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = CASES["clock-span-without-a-start"]
    write = corpus.genai_ingest.write_ingest_capsule_finalized
    with corpus.sandbox(tmp_path) as root:

        def overwrite(*args: Any, **kwargs: Any) -> Any:
            (root / corpus.OUTSIDE_FILE).write_text("changed", encoding="utf-8")
            return write(*args, **kwargs)

        monkeypatch.setattr(corpus.genai_ingest, "write_ingest_capsule_finalized", overwrite)
        outcome = corpus.run_case(case, root)

    assert outcome["mismatches"] == ["an existing file changed or was removed"]


def test_the_sandbox_is_offline_and_leaves_the_caller_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    connect, cwd = socket.socket.connect, Path.cwd()
    with corpus.sandbox(tmp_path), socket.socket() as sock:
        with pytest.raises(corpus.NetworkUsed):
            sock.connect(("192.0.2.1", 80))
        assert "NOVA_CAPTURE_LEVEL" not in corpus.os.environ
    assert (socket.socket.connect, Path.cwd()) == (connect, cwd)
    assert corpus.os.environ["NOVA_CAPTURE_LEVEL"] == "forensic"


def test_what_has_no_released_export_is_not_run_and_says_why() -> None:
    released = corpus.run({**MANIFEST, "cases": []})["released_implementations"]

    assert {r["status"] for r in released} <= {"RUN", "NOT_RUN"}
    not_run = [r for r in released if r["status"] == "NOT_RUN"]
    assert not_run and all(r["reason"] for r in not_run)
    for entry in released:
        for export in entry.get("exports", []):
            assert export["input_sha256"] and export["output_sha256"]


def test_the_tests_the_manifest_points_at_exist() -> None:
    for entry in MANIFEST["covered_elsewhere"]:
        name, test = entry["test"].split("::")
        tree = ast.parse((REPO / name).read_text(encoding="utf-8"))
        assert test in {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}, entry["test"]
