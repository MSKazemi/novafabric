"""The rules of the comparison harness, without Airflow: each store read, damaged and scored.

The stores here have the shapes that the pinned versions document. That the real ones look the
same is shown only by a run of ``integrations/airflow/compare/run.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent
COMPARE = REPO / "integrations" / "airflow" / "compare"
sys.path[:0] = [str(COMPARE), str(REPO / "integrations" / "airflow" / "src")]

import run  # noqa: E402
import score  # noqa: E402
from novafabric_airflow import evidence, receipts  # noqa: E402

ERROR = "error: no stock column in late.json"
#: Attempt to (state, exit code, input, output).
RAN: dict[score.Attempt, tuple[str, int, str, str]] = {
    score.RETRY_1: ("failed", 3, "a" * 64, "1" * 64),
    score.RETRY_2: ("success", 0, "b" * 64, "2" * 64),
    ("shell", -1, 1): ("success", 0, "c" * 64, "3" * 64),
    ("mapped", 0, 1): ("success", 0, "c" * 64, "4" * 64),
    ("mapped", 1, 1): ("success", 0, "c" * 64, "5" * 64),
}
TRUTH = {
    attempt: {
        "exit_code": code,
        "input_sha256": read,
        "output_sha256": wrote,
        "error_line": ERROR if code else None,
    }
    for attempt, (_, code, read, wrote) in RAN.items()
}


def airflow_store(root: Path, coded: bool) -> Path:
    root.mkdir(parents=True)
    tries, events = [], []
    for attempt, (state, code, read, wrote) in RAN.items():
        task, index, number = attempt
        place = {"task_id": task, "map_index": index, "try_number": number}
        tries.append({**place, "state": state})
        events.append({**place, "map_index": None if index < 0 else index, "event": "running"})
        lines = ["tool: lookup_stock(item='widget')", *([ERROR] if code else [])]
        if coded:
            facts = {
                "try_number": number,
                "exit_code": code,
                "input_sha256": read,
                "output_sha256": wrote,
            }
            lines.append(score.FACTS + json.dumps(facts))
        else:
            lines.append(f"Command exited with return code {code}")
        path = score.log_path(root, attempt)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps({"event": line}) + "\n" for line in lines))
    (root / "api.json").write_text(json.dumps({"tries": tries, "event_logs": events}))
    return root


def lineage_store(root: Path, coded: bool, *, counts: bool = True) -> Path:
    root.mkdir(parents=True)
    events: list[dict[str, Any]] = []
    for (task, index, number), (state, code, read, wrote) in RAN.items():
        ti: dict[str, Any] = {"try_number": number, "map_index": None if index < 0 else index}
        if index >= 0 and counts:
            ti["expanded_ti_count"] = 2
        end = "COMPLETE" if state == "success" else "FAIL"
        for kind in ("START", *(["RUNNING"] if coded else []), end):
            facets: dict[str, Any] = {"airflow": {"taskInstance": ti, "task": {"task_id": task}}}
            if kind == "FAIL":
                said = f"exit status {code}: {ERROR}" if coded else f"exit code {code}."
                facets["errorMessage"] = {"message": said, "stackTrace": f"E: {said}\n"}
            event: dict[str, Any] = {
                "eventType": kind,
                "run": {"facets": facets},
                "inputs": [],
                "outputs": [],
            }
            if kind == "RUNNING":
                event["inputs"] = [{"facets": {"version": {"datasetVersion": read}}}]
                event["outputs"] = [{"facets": {"version": {"datasetVersion": wrote}}}]
            events.append(event)
    states = {"retry": "success", "shell": "success", "mapped": "success"}
    last = {"eventType": "COMPLETE", "run": {"facets": {"airflowState": {"tasksState": states}}}}
    events.append(last)
    (root / "events.ndjson").write_text("".join(json.dumps(e) + "\n" for e in events))
    return root


def nova_store(root: Path) -> Path:
    (root / "receipts").mkdir(parents=True)
    for (task, index, number), (_, code, _, wrote) in RAN.items():
        name = f"{task}.{index}.{number}"
        capsule = root / "capsules" / name
        (capsule / "outputs").mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(f"run_id: x\nexit_code: {code}\nstatus: x\n")
        (capsule / "outputs" / "stderr.txt").write_text(f"{ERROR}\n" if code else "")
        files = [] if task == "shell" else [{"path": "x", "sha256": f"sha256:{wrote}"}]
        effects = {"complete": task != "shell", "files": files}
        (capsule / "file-effects.json").write_text(json.dumps(effects))
        receipt = {
            "task_id": task,
            "map_index": index,
            "try_number": number,
            "capsule_path": name,
        }
        (root / "receipts" / f"{name}.json").write_text(json.dumps(receipt))
    return root


BUILD: dict[str, tuple[str, Callable[[Path], Path]]] = {
    "airflow": ("airflow", lambda p: airflow_store(p, coded=False)),
    "airflow+code": ("airflow", lambda p: airflow_store(p, coded=True)),
    "openlineage": ("openlineage", lambda p: lineage_store(p, coded=False)),
    "openlineage+code": ("openlineage", lambda p: lineage_store(p, coded=True)),
    "novafabric": ("novafabric", nova_store),
}


def results(label: str, tmp_path: Path) -> dict[tuple[str, str], str]:
    store, build = BUILD[label]
    root = build(tmp_path / label)
    cells = score.ask(label, score.READERS[store](root), TRUTH)
    cells += score.ask_lost(label, store, root, tmp_path)
    return {(c.question, c.case): c.result for c in cells}


@pytest.mark.parametrize("label", ["airflow+code", "openlineage+code"])
def test_a_store_with_the_authors_code_can_answer_everything_it_holds(
    label: str, tmp_path: Path
) -> None:
    """The harness must be able to give the other two full marks, or it is rigged."""
    found = {key: value for key, value in results(label, tmp_path).items() if key[0] != "lost"}
    assert set(found.values()) == {score.CORRECT}


def test_plain_airflow_keeps_the_reason_and_the_list_but_no_digest(tmp_path: Path) -> None:
    found = results("airflow", tmp_path)
    assert found["reason", "failed try"] == score.CORRECT
    assert found["retry changed", "exit_codes"] == score.CORRECT
    assert found["lost", "nothing lost"] == found["lost", "end of try 2"] == score.CORRECT
    assert found["origin", "last try"] == found["retry changed", "output"] == score.NO_ANSWER


def test_airflow_whose_own_rows_are_gone_says_that_nothing_was_lost(tmp_path: Path) -> None:
    found = results("airflow", tmp_path)
    assert found["lost", "all of try 1"] == score.CORRECT  # the number 2 gives it away
    assert found["lost", "all of try 2"] == score.WRONG


def test_openlineage_sees_a_lost_attempt_in_the_last_event_of_the_dag_run(tmp_path: Path) -> None:
    found = results("openlineage", tmp_path)
    assert {v for (q, _), v in found.items() if q == "lost"} == {score.CORRECT}
    assert found["reason", "failed try"] == score.NO_ANSWER
    assert found["retry changed", "exit_codes"] == score.CORRECT


def test_openlineage_without_the_number_of_indexes_does_not_say_nothing_was_lost(
    tmp_path: Path,
) -> None:
    root = lineage_store(tmp_path / "s", coded=True, counts=False)
    assert score.lost(score.read_openlineage(root)) is None


def test_novafabric_loses_where_it_should(tmp_path: Path) -> None:
    found = results("novafabric", tmp_path)
    assert found["origin", "failed try"] == found["origin", "mapped task"] == score.CORRECT
    assert found["origin", "written by a shell"] == score.NO_ANSWER
    assert found["origin", "written by nobody"] == score.NO_ANSWER
    assert found["retry changed", "input"] == score.NO_ANSWER
    # Alone it has no list of attempts, so it can neither say "nothing" nor miss the last try.
    assert found["lost", "nothing lost"] == found["lost", "all of try 2"] == score.NO_ANSWER


def test_beside_airflow_a_store_borrows_its_list_and_facts(tmp_path: Path) -> None:
    beside = score.read_airflow(airflow_store(tmp_path / "a", coded=False))
    root = nova_store(tmp_path / "n")
    cells = score.ask_lost("both", "novafabric", root, tmp_path, beside)
    assert {c.result for c in cells} == {score.CORRECT}
    lineage = score.read_openlineage(lineage_store(tmp_path / "o", coded=False))
    assert score.reason(score.with_airflow(lineage, beside), score.RETRY_1) == ERROR


def test_an_empty_store_is_never_right() -> None:
    empty = score.Evidence({})
    assert {c.result for c in score.ask("empty", empty, TRUTH)} == {score.NO_ANSWER}
    assert score.lost(empty) is None


def test_the_program_writes_the_truth(tmp_path: Path) -> None:
    truth = tmp_path / "truth.ndjson"
    given = tmp_path / "in.json"

    def execute(task: str, index: int = -1, *more: str) -> int:
        command = [sys.executable, str(COMPARE / "workload.py"), "--truth", str(truth)]
        command += ["--task", task, "--index", str(index), "--input", str(given)]
        command += ["--out", str(tmp_path / f"{task}.{index}"), *more]
        return subprocess.run(command, capture_output=True, check=False, timeout=60).returncode

    given.write_text('{"note": 1}')
    assert execute("retry") == 3
    assert score.preconditions(score.read_truth(truth)) != []
    given.write_text('{"stock": 7}')
    assert execute("retry") == execute("shell", -1, "--shell") == 0
    assert execute("mapped", 0) == execute("mapped", 1) == 0
    assert score.preconditions(score.read_truth(truth)) == []


def test_numbers_and_the_table() -> None:
    assert [score.percentile([3, 1, 2, 4], p) for p in (50, 95)] == [2, 4]
    assert score.percentile([], 50) is None
    cells = [score.Cell("q", "c", "a", score.CORRECT), score.Cell("q", "c", "a", score.WRONG)]
    assert "| q | c | 1 correct, 1 wrong | not asked |" in score.table(cells, ["a", "b"])


@pytest.mark.parametrize(
    ("count", "ranks"),
    [(1, None), (5, None), (6, (1, 6)), (10, (2, 9)), (30, (10, 21))],
)
def test_the_interval_of_a_median_is_two_of_the_samples(
    count: int, ranks: tuple[int, int] | None
) -> None:
    values = [float(n) for n in range(count, 0, -1)]  # the value is its own rank
    assert score.median_interval(values) == ranks


def test_a_wider_level_needs_more_samples() -> None:
    values = [float(n) for n in range(1, 9)]
    assert score.median_interval(values, 0.95) == (1.0, 8.0)
    assert score.median_interval(values, 0.999) is None


def test_the_processor_time_has_its_own_table() -> None:
    assert run.cpu_table([{"arm": "airflow"}]) == ""
    rounds = [{"cpu": {"alone": [0.02] * 3, "captured": [0.5] * 3, "verify": [0.2] * 3}}] * 2
    text = run.cpu_table(rounds)
    assert "| the program under `nova capture` | 6 | 0.500 | 0.500 to 0.500 | 0.500 |" in text
    assert "| `nova verify` of one capsule | 6 | 0.200 | 0.200 to 0.200 | 0.200 |" in text
    few = run.cpu_table([{"cpu": {"alone": [0.1], "captured": [0.1], "verify": [0.1]}}])
    assert "| the program alone | 1 | 0.100 | none to none | 0.100 |" in few


def test_the_processor_time_of_a_command_and_of_its_failure() -> None:
    env = dict(os.environ)
    busy = [sys.executable, "-c", "sum(range(3_000_000))"]
    assert run._cpu(busy, env) > 0
    with pytest.raises(RuntimeError, match="exited 4"):
        run._cpu([sys.executable, "-c", "raise SystemExit(4)"], env)


def test_the_costs_name_the_offline_check_and_the_spread_of_the_rounds() -> None:
    def one(arm: str, seconds: list[float], checks: list[float]) -> dict[str, Any]:
        cost = {"seconds": seconds, "own_store_bytes": 1, "task_log_bytes": 1}
        return {"arm": arm, "cells": [], "cost": {arm: cost}, "verify_seconds": checks}

    rounds = [
        one("airflow", [0.1], []),
        one("novafabric", [1.0, 1.1, 1.2], [0.3, 0.4]),
        one("novafabric", [2.0, 2.1, 2.2], [0.5]),
    ]
    step = {"seconds": 1.0, "bytes": 1, "packages": 1}
    steps = dict.fromkeys(("openlineage", "novafabric", "novafabric-provider"), step)
    costs, text = run.summary(rounds, {"steps": steps})
    ours = costs["novafabric"]
    assert (ours["offline_checks"], ours["offline_check_p50_s"]) == (3, 0.4)
    assert (ours["task_p50_s_lowest_round"], ours["task_p50_s_highest_round"]) == (1.1, 2.1)
    assert "| offline_check_p50_s | none | 0.400 |" in text


def test_the_stores_and_the_truth_are_kept_but_no_key(tmp_path: Path) -> None:
    kept = {
        "round-1-novafabric/stores/incident_captured/novafabric/ca.crt.pem",
        "round-1-novafabric/root/incident_captured/truth.ndjson",
    }
    for name in (*kept, "round-1-novafabric/nova-home/keys/novaseal/key.pem"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    with tarfile.open(run.keep_stores(tmp_path)) as archive:
        assert {m.name for m in archive.getmembers() if m.isfile()} == kept


def test_the_result_names_the_commit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if (REPO / ".git").exists():
        source = run._source()
        assert len(source["commit"]) == 40
        assert source["modified"] in (True, False)
    monkeypatch.setattr(run.check, "REPO", tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert run._source() == {"commit": None, "modified": None}


def test_the_set_up_that_is_counted_is_the_set_up_that_is_used(tmp_path: Path) -> None:
    source = (COMPARE / "compare_dags.py").read_text(encoding="utf-8")
    assert all(score.code_lines(source, arm) > 0 for arm in run.ARMS)
    prefix = "AIRFLOW__OPENLINEAGE__"
    for arm in run.ARMS:
        env = run.Deployment(tmp_path, tmp_path / arm, arm, 1, 1).env
        named = {k.removeprefix(prefix).lower() for k in env if k.startswith(prefix)}
        counted = {setting.split()[-1] for setting in run.SETUP[arm]["settings"]}
        assert named - {"disabled"} == counted
        assert ("disabled" in named) == (arm != "openlineage")


def test_every_setting_has_a_source_in_the_method_page() -> None:
    page = (COMPARE / "README.md").read_text(encoding="utf-8").splitlines()
    for arm in run.ARMS:
        for what in (*run.SETUP[arm]["settings"], *run.SETUP[arm]["commands"]):
            (row,) = [line for line in page if line.startswith("|") and f"`{what}`" in line]
            assert "](" in row, what


@pytest.mark.parametrize(
    ("printed", "code", "expected"),
    [
        ('{"valid": true}', 0, False),
        ('{"valid": false}', 1, True),
        ("", 1, None),  # a crash of Python also exits 1
        ("Traceback (most recent call last):", 1, None),
        ('{"valid": true}', 1, None),
        ('{"valid": false}', 0, None),
        ('{"valid": 0}', 1, None),
        ("[]", 1, None),
        ("", 0, None),
        ('{"valid": false}', 2, None),
    ],
)
def test_a_crash_of_the_check_is_an_error_and_not_a_change(
    tmp_path: Path, printed: str, code: int, expected: bool | None
) -> None:
    capsule = tmp_path / "store" / "capsules" / "capsule"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: capsule\n", encoding="utf-8")
    root = tmp_path / "store"
    (root / "receipts").mkdir()
    assert receipts.record(evidence.Attempt("d", "r", "retry", -1, 1), str(capsule),
                           str(root / "capsules"), str(root / "receipts"))
    nova = tmp_path / "nova"
    nova.write_text(f"#!/bin/sh\ncat <<'END'\n{printed}\nEND\nexit {code}\n", encoding="utf-8")
    nova.chmod(0o755)
    live: Any = SimpleNamespace(nova=str(nova), env=dict(os.environ))
    verifier = run.Verifier(live, tmp_path)
    if expected is None:
        with pytest.raises(RuntimeError, match="nova verify of"):
            verifier.altered(root)
    else:
        assert verifier.altered(root) is expected


def test_a_third_party_finds_each_change(tmp_path: Path) -> None:
    """Real captures and a real ``nova verify``, without Airflow."""
    nova = str(Path(sys.executable).with_name("nova"))
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA", "XDG_"))}
    env |= {"HOME": str(home), "NOVAFABRIC_HOME": str(home / "nova")}
    subprocess.run([nova, "seal", "init"], env=env, check=True, capture_output=True, timeout=120)
    root = tmp_path / "store"
    (root / "capsules").mkdir(parents=True)
    (root / "receipts").mkdir()
    ca = home / "nova" / "keys" / "novaseal" / "ca.crt.pem"
    (root / "ca.crt.pem").write_bytes(ca.read_bytes())
    given, truth_file = tmp_path / "in.json", tmp_path / "truth"
    for number, text, code in ((1, '{"note": 1}', 3), (2, '{"stock": 7}', 0)):
        given.write_text(text)
        base = tmp_path / f"try-{number}"
        command = [nova, "capture", "--output-dir", str(base), "--", sys.executable]
        command += [str(COMPARE / "workload.py"), "--truth", str(truth_file), "--task", "retry"]
        command += ["--input", str(given), "--out", str(tmp_path / "out.json")]
        done = subprocess.run(command, env=env, check=False, capture_output=True, timeout=120)
        assert done.returncode == code
        (made,) = [path.parent for path in base.glob("*/capsule.yaml")]
        capsule = made.rename(root / "capsules" / made.name)
        attempt = evidence.Attempt("d", "r", "retry", -1, number)
        assert receipts.record(
            attempt, str(capsule), str(root / "capsules"), str(root / "receipts")
        )

    truth = score.read_truth(truth_file)
    found = score.read_novafabric(root)
    for which in (score.RETRY_1, score.RETRY_2):
        assert score.origin(found, truth[which]["output_sha256"]) == [which]
    assert score.reason(found, score.RETRY_1) == "error: no stock column in in.json"
    changed = {"exit_codes": [3, 0], "output": True, "input": None}
    assert score.retry_changed(found, "retry") == changed

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    live: Any = SimpleNamespace(nova=nova, nova_python=sys.executable, env=env)
    cells, _ = run.ask_altered("novafabric", "novafabric", root, live, scratch)
    answers = {c.case: c.result for c in cells}
    # Also the swapped tries, by the start times that the seal covers.
    assert answers == dict.fromkeys(dict(run.CHANGES), score.CORRECT)
