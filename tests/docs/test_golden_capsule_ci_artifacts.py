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

"""The ``golden-capsule`` job's artifact: an exact allowlist of synthetic files.

It must carry each variant's ``nova verify --json`` result for both profiles (the
zero-key one records an unsealed capsule, ``valid: false``, by design), and nothing that
could hold key material, a capsule tree or a runner home directory. The bounded verdict of
the replay-fidelity and compatibility oracles is a separate artifact: the release receipt
check reads the exact member list of ``golden-capsule``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TEMP = "${{ runner.temp }}"
ALLOWLIST = {
    f"{TEMP}/golden/*/evidence-lab-report.json",
    f"{TEMP}/golden/*/diff.json",
    f"{TEMP}/golden/*/negative/",
    f"{TEMP}/golden/*/unsafe/verify.json",
    f"{TEMP}/golden/*/corrected/verify.json",
}
VERDICT_PATH = f"{TEMP}/golden/oracle-verdict.txt"
PROFILES = ("zero-key", "signed-offline")
VARIANTS = ("unsafe", "corrected")


def _job() -> dict[str, Any]:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job: dict[str, Any] = doc["jobs"]["golden-capsule"]
    return job


def _step(name: str) -> dict[str, Any]:
    matches = [s for s in _job()["steps"] if str(s.get("name", "")).startswith(name)]
    assert len(matches) == 1, f"expected one step named {name!r}"
    step: dict[str, Any] = matches[0]
    return step


def _verdict_upload() -> dict[str, Any]:
    step = _step("Upload the oracle verdict")
    assert str(step["uses"]).startswith("actions/upload-artifact@")
    with_: dict[str, Any] = step["with"]
    return with_


def _upload() -> dict[str, Any]:
    step = _step("Upload the golden-capsule reports")
    assert str(step["uses"]).startswith("actions/upload-artifact@")
    with_: dict[str, Any] = step["with"]
    return with_


def test_the_artifact_is_exactly_the_allowlist() -> None:
    paths = {line.strip() for line in str(_upload()["path"]).splitlines() if line.strip()}
    assert paths == ALLOWLIST


def test_only_negative_is_a_directory_every_other_entry_is_one_json_file() -> None:
    # A directory entry such as golden/*/unsafe/ would also sweep in capsules/ (and with
    # them any key or prompt text); only the negative verifier outputs are a directory.
    for line in str(_upload()["path"]).splitlines():
        entry = line.strip()
        if not entry:
            continue
        if entry.endswith("/"):
            assert entry == f"{TEMP}/golden/*/negative/", entry
        else:
            assert entry.endswith(".json") and "**" not in entry, entry


def test_retention_and_failure_semantics_are_unchanged() -> None:
    step = _step("Upload the golden-capsule reports")
    assert step["if"] == "always()"  # a red run still keeps what was written
    assert _upload()["retention-days"] == 7
    assert _upload()["if-no-files-found"] == "warn"


def test_the_result_check_runs_after_the_walkthrough_and_before_the_upload() -> None:
    names = [str(s.get("name", "")) for s in _job()["steps"]]
    walk = next(i for i, n in enumerate(names) if n.startswith("EvidenceLab walkthrough"))
    check = names.index("Every variant's verifier result was written")
    upload = next(i for i, n in enumerate(names) if n.startswith("Upload the golden-capsule"))
    assert walk < check < upload
    assert "if" not in _job()["steps"][check]  # runs only when the walkthrough succeeded


def _run_check(tmp_path: Path, present: set[tuple[str, str]], empty: bool = False) -> Any:
    for profile in PROFILES:
        for variant in VARIANTS:
            if (profile, variant) in present:
                target = tmp_path / "golden" / profile / variant / "verify.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("" if empty else '{"valid": true}\n', encoding="utf-8")
    return subprocess.run(
        ["bash", "-e", "-c", str(_step("Every variant's verifier result was written")["run"])],
        env={"PATH": "/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


ALL = {(p, v) for p in PROFILES for v in VARIANTS}
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@needs_bash
def test_the_result_check_passes_when_all_four_results_exist(tmp_path: Path) -> None:
    proc = _run_check(tmp_path, ALL)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::error::" not in proc.stdout


@needs_bash
@pytest.mark.parametrize("missing", sorted(ALL))
def test_the_result_check_fails_naming_a_missing_result(
    tmp_path: Path, missing: tuple[str, str]
) -> None:
    proc = _run_check(tmp_path, ALL - {missing})
    assert proc.returncode == 1
    profile, variant = missing
    assert f"golden/{profile}/{variant}/verify.json" in proc.stdout
    assert proc.stdout.count("::error::") == 1


@needs_bash
def test_an_empty_result_counts_as_missing(tmp_path: Path) -> None:
    proc = _run_check(tmp_path, ALL, empty=True)
    assert proc.returncode == 1
    assert proc.stdout.count("::error::") == 4


VERDICT_STEP = "Record the oracle verdict"
PYTEST_LOG = """\
...........F....s.
=================================== FAILURES ===================================
____________________________ test_something_diverges ____________________________
/home/runner/work/novafabric/novafabric/tests/x.py:7: in test_something_diverges
    token = "sk-should-never-be-in-the-artifact"
=========================== short test summary info ============================
SKIPPED [1] tests/replay/fidelity/test_x.py:3: optional client missing
FAILED tests/replay/fidelity/test_x.py::test_something_diverges - AssertionError: no
1 failed, 16 passed, 1 skipped in 12.34s
"""


def test_the_verdict_step_sits_between_the_oracles_and_its_upload_and_always_runs() -> None:
    names = [str(s.get("name", "")) for s in _job()["steps"]]
    oracles = next(i for i, n in enumerate(names) if n.startswith("Replay fidelity oracles"))
    verdict = next(i for i, n in enumerate(names) if n.startswith(VERDICT_STEP))
    upload = next(i for i, n in enumerate(names) if n.startswith("Upload the oracle verdict"))
    assert oracles < verdict < upload
    assert _job()["steps"][verdict]["if"] == "always()"  # a red run keeps its verdict
    assert _job()["steps"][upload]["if"] == "always()"


def test_the_verdict_is_its_own_artifact_not_a_golden_capsule_member() -> None:
    # The release receipt check reads the exact member list of the golden-capsule
    # artifact, so the verdict travels separately.
    assert _verdict_upload()["name"] == "golden-capsule-oracle-verdict"
    assert str(_verdict_upload()["path"]).strip() == VERDICT_PATH
    assert _verdict_upload()["retention-days"] == 7
    assert _verdict_upload()["if-no-files-found"] == "warn"
    assert _upload()["name"] == "golden-capsule"
    assert "oracle-verdict" not in str(_upload()["path"])


def _run_verdict(tmp_path: Path, log: str | None) -> tuple[Any, str]:
    if log is not None:
        (tmp_path / "fidelity.log").write_text(log, encoding="utf-8")
    proc = subprocess.run(
        ["bash", "-e", "-c", str(_step(VERDICT_STEP)["run"])],
        env={"PATH": "/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    out = tmp_path / "golden" / "oracle-verdict.txt"
    return proc, out.read_text(encoding="utf-8") if out.exists() else ""


@needs_bash
def test_the_verdict_keeps_the_outcome_lines_and_drops_everything_else(tmp_path: Path) -> None:
    proc, text = _run_verdict(tmp_path, PYTEST_LOG)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "1 failed, 16 passed, 1 skipped in 12.34s" in text
    assert "FAILED tests/replay/fidelity/test_x.py::test_something_diverges" in text
    assert "SKIPPED [1] tests/replay/fidelity/test_x.py:3" in text
    # tracebacks, local paths and source lines never reach the artifact
    assert "sk-should-never" not in text
    assert "/home/runner" not in text
    assert "FAILURES" not in text


@needs_bash
def test_a_green_run_records_its_pass_count(tmp_path: Path) -> None:
    proc, text = _run_verdict(tmp_path, "....................\n123 passed in 45.00s\n")
    assert proc.returncode == 0
    assert text.strip() == "123 passed in 45.00s"


@needs_bash
def test_a_missing_log_is_recorded_not_silently_empty(tmp_path: Path) -> None:
    proc, text = _run_verdict(tmp_path, None)
    assert proc.returncode == 0
    assert "did not reach pytest" in text


@needs_bash
def test_a_log_without_any_outcome_line_is_recorded_not_silently_empty(tmp_path: Path) -> None:
    proc, text = _run_verdict(tmp_path, "Traceback (most recent call last):\n  boom\n")
    assert proc.returncode == 0
    assert "no verdict line" in text
    assert "boom" not in text


@needs_bash
def test_the_verdict_is_bounded_in_lines_and_width(tmp_path: Path) -> None:
    log = "".join(f"FAILED tests/t.py::t{i} - {'x' * 900}\n" for i in range(500))
    proc, text = _run_verdict(tmp_path, log)
    assert proc.returncode == 0
    lines = text.splitlines()
    assert len(lines) == 200
    assert max(len(line) for line in lines) <= 300
