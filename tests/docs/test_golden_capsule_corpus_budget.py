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

"""The replay-fidelity corpus has a five-minute target for its serial run in CI.

The corpus grows one scenario at a time, so without a check it would pass the budget unnoticed.
``scripts/check_corpus_budget.py`` adds up the corpus tests' own durations from the JUnit report
of the ``golden-capsule`` oracle step. It warns at the target and fails at 1.5 times it, so
runner speed alone does not turn CI red. The other tests that share that step do not count.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_corpus_budget.py"
ORACLE_STEP = "Replay fidelity oracles and the default-level replay limitation"
BUDGET_STEP = "Replay fidelity corpus time budget"
REPORT = '"$RUNNER_TEMP/fidelity-junit.xml"'
CORPUS = "tests.replay.fidelity.test_fidelity_corpus"
OTHER = "tests.test_golden_capsule_compat"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_corpus_budget", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(tmp_path: Path, *cases: tuple[str, str]) -> Path:
    body = "".join(f'<testcase classname="{c}" name="t" time="{t}"/>' for c, t in cases)
    path = tmp_path / "junit.xml"
    path.write_text(f"<testsuites><testsuite>{body}</testsuite></testsuites>", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("seconds", "exit_code", "annotation"),
    [
        (299.9, 0, None),
        (300.0, 0, "::warning::"),
        (449.9, 0, "::warning::"),
        (450.0, 1, "::error::"),
        (900.0, 1, "::error::"),
    ],
)
def test_it_warns_at_five_minutes_and_fails_at_seven_and_a_half(
    seconds: float,
    exit_code: int,
    annotation: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = _script()
    monkeypatch.setattr(script, "corpus_seconds", lambda _report: (3, seconds))
    assert script.main([str(tmp_path / "junit.xml")]) == exit_code
    out = capsys.readouterr().out
    found = [mark for mark in ("::warning::", "::error::") if mark in out]
    assert found == ([annotation] if annotation else []), out


def test_the_durations_of_the_corpus_tests_are_added_up(tmp_path: Path) -> None:
    report = _report(tmp_path, (CORPUS, "150.0"), (CORPUS, "300.0"))
    assert _script().corpus_seconds(report) == (2, 450.0)
    assert _script().main([str(report)]) == 1


def test_tests_outside_the_corpus_do_not_count(tmp_path: Path) -> None:
    report = _report(tmp_path, (CORPUS, "10.0"), (OTHER, "900.0"))
    assert _script().corpus_seconds(report) == (1, 10.0)


@pytest.mark.parametrize(
    "content",
    [
        None,  # the report was never written
        "not xml",
        "<testsuites/>",
        f'<testsuites><testcase classname="{OTHER}" time="1.0"/></testsuites>',
        f'<testsuites><testcase classname="{CORPUS}"/></testsuites>',
        f'<testsuites><testcase classname="{CORPUS}" time="soon"/></testsuites>',
        f'<testsuites><testcase classname="{CORPUS}" time="nan"/></testsuites>',
    ],
)
def test_a_report_that_cannot_show_the_duration_fails(tmp_path: Path, content: str | None) -> None:
    report = tmp_path / "junit.xml"
    if content is not None:
        report.write_text(content, encoding="utf-8")
    assert _script().main([str(report)]) == 1


def test_pytest_names_corpus_tests_the_way_the_script_matches_them(tmp_path: Path) -> None:
    """A real report, so a change in pytest's JUnit naming cannot leave the check matching nothing."""
    corpus = tmp_path / "tests" / "replay" / "fidelity"
    corpus.mkdir(parents=True)
    for package in (tmp_path / "tests", tmp_path / "tests" / "replay", corpus):
        (package / "__init__.py").write_text("", encoding="utf-8")
    (corpus / "test_one.py").write_text("def test_one() -> None:\n    pass\n", encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    report = tmp_path / "junit.xml"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}"]
        + ["tests/replay/fidelity"],
        cwd=tmp_path,
        capture_output=True,
        timeout=60,
        check=True,
    )
    count, _ = _script().corpus_seconds(report)
    assert count == 1


def _steps() -> list[dict[str, Any]]:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = doc["jobs"]["golden-capsule"]["steps"]
    return steps


def _index(name: str) -> int:
    matches = [i for i, s in enumerate(_steps()) if str(s.get("name", "")).startswith(name)]
    assert len(matches) == 1, f"expected one step named {name!r}"
    return matches[0]


def test_the_oracle_step_writes_the_report_and_runs_serially() -> None:
    run = str(_steps()[_index(ORACLE_STEP)]["run"])
    assert f"--junitxml={REPORT}" in run
    parallel = [w for w in run.split() if w.startswith(("-n", "--numprocesses", "--dist"))]
    assert parallel == [], "the budget is for a serial run"


def test_the_budget_is_checked_after_the_oracles_and_blocks_the_job() -> None:
    step = _steps()[_index(BUDGET_STEP)]
    assert _index(BUDGET_STEP) > _index(ORACLE_STEP)
    assert str(step["run"]).split() == ["python3", "scripts/check_corpus_budget.py", REPORT]
    assert "if" not in step and "continue-on-error" not in step
