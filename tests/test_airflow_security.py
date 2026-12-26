"""Hostile input to integrations/airflow: shell text, paths, file names and fake tokens.

Airflow is not imported: the operators run against a stand-in for its Task SDK, with the
values Airflow would have rendered. ``integrations/airflow/live/check.py`` has the same
cases with real DAG conf, params and a connection.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

import novafabric_airflow  # noqa: E402
from novafabric_airflow import (  # noqa: E402
    archive,
    completeness,
    evidence,
    lineage,
    mlflow_join,
    receipts,
)

from novafabric.evidence.merkle import capsule_root as nova_capsule_root  # noqa: E402
from novafabric.evidence.signing import generate_keypair  # noqa: E402

OPERATORS = "novafabric_airflow.operators"
RUN_ID = "01MAHV03GR9WB4G9YZR1YXFRFF"
ATTEMPT = evidence.Attempt("d", "r", "run", -1, 1)
TASK: dict[str, Any] = {"dag_id": "d", "dag_run_id": "r", "task_id": "run", "map_index": -1}


def _hostile(marker: Path) -> list[str]:
    """Texts that a shell would run, or that a parser could take for an option."""
    return [
        f"; touch {marker}", f"$(touch {marker})", f"`touch {marker}`", f"a\ntouch {marker}\n",
        f"| touch {marker} &", "--output-dir=/nowhere", "-o", "--help", "--", "", " ", "'\"\\",
        "*", "$HOME", "{{ 7 * 7 }}", "\x01\x1b[31m", "é\U0001f600",
    ]


@pytest.fixture
def operators(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    class BaseOperator:
        def __init__(self, **kwargs: Any) -> None:
            self.task_id = kwargs.get("task_id")

    def forget() -> None:
        sys.modules.pop(OPERATORS, None)
        vars(novafabric_airflow).pop("operators", None)

    sdk = ModuleType("airflow.sdk")
    sdk.BaseOperator = BaseOperator  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "airflow", ModuleType("airflow"))
    monkeypatch.setitem(sys.modules, "airflow.sdk", sdk)
    forget()
    yield importlib.import_module(OPERATORS)
    forget()


def _instance(attempt: evidence.Attempt, store: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        dag_id=attempt.dag_id, run_id=attempt.dag_run_id, task_id=attempt.task_id,
        map_index=attempt.map_index, try_number=attempt.try_number,
        xcom_push=lambda key, value: store.update({key: value}),
        xcom_pull=lambda task_ids, key, map_indexes: store.get(key))


def _stand_in(tmp_path: Path) -> tuple[str, Path]:
    """A ``nova`` that logs its argv, and for ``capture`` writes a small capsule."""
    calls = tmp_path / "calls.ndjson"
    script = tmp_path / "nova"
    script.write_text(
        f"#!{sys.executable}\nimport json, pathlib, sys\n"
        f"open({str(calls)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'capture':\n"
        f"    capsule = pathlib.Path(sys.argv[3], {RUN_ID!r})\n"
        "    capsule.mkdir()\n"
        "    (capsule / 'capsule.yaml').write_text('run_id: x')\n",
        encoding="utf-8")
    script.chmod(0o755)
    return str(script), calls


def _real_nova() -> str:
    found = shutil.which("nova")
    if found is None:
        pytest.skip("the nova command is not on PATH")
    return found


def _roots(tmp_path: Path) -> tuple[Path, Path]:
    capsules, store = tmp_path / "capsules", tmp_path / "receipts"
    capsules.mkdir()
    store.mkdir()
    return capsules, store


def _capsule(
    capsules: Path, attempt: evidence.Attempt = ATTEMPT, unique: str = "u", run_id: str = RUN_ID
) -> Path:
    capsule = capsules / attempt.directory_name() / unique / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n", encoding="utf-8")
    return capsule


# -- shell text ----------------------------------------------------------------


def test_hostile_values_reach_nova_as_single_arguments(
    operators: ModuleType, tmp_path: Path
) -> None:
    nova, calls = _stand_in(tmp_path)
    capsules, store = _roots(tmp_path)
    marker = tmp_path / "shell-ran"
    arguments = _hostile(marker)
    for value in arguments[:6]:
        calls.unlink(missing_ok=True)
        hostile: Any = value  # Airflow gives an int as map index; a text is no way in either
        attempt = evidence.Attempt(value, value, value, hostile, 1)
        xcom: dict[str, Any] = {}
        operators.NovaCaptureOperator(
            task_id="run", command=["agent"], arguments=arguments, capsule_root=str(capsules),
            receipt_root=str(store), nova_executable=nova,
        ).execute({"ti": _instance(attempt, xcom)})
        # The scheduler's identifiers reach neither the argv nor a path, only a digest does.
        capture = json.loads(calls.read_text(encoding="utf-8"))
        capsule = Path(xcom[operators.XCOM_KEY]["capsule_dir"])
        assert capsule.parent.parent == capsules / attempt.directory_name()
        assert capture == ["capture", "--output-dir", str(capsule.parent), "--",
                           "agent", *arguments]
        assert xcom[operators.XCOM_KEY]["dag_run_id"] == value

        operators.NovaVerifyOperator(
            task_id="check", capture_task_id=attempt.task_id, capsule_root=str(capsules),
            nova_executable=nova, require_seal=True, ca_bundle="/ca.pem",
        ).execute({"ti": _instance(replace(attempt, try_number=9), xcom)})
        assert [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()] == [
            capture, ["validate", str(capsule)],
            ["verify", "--ca-bundle", "/ca.pem", str(capsule)]]
    assert not marker.exists()


def test_the_real_nova_hands_hostile_arguments_to_the_command_unchanged(tmp_path: Path) -> None:
    nova = _real_nova()
    capsules, _ = _roots(tmp_path)
    marker, got = tmp_path / "shell-ran", tmp_path / "argv.json"
    # A name that is not UTF-8 arrives in Python as a surrogate.
    hostile = [*_hostile(marker), "\udc80"]
    outcome = evidence.capture(
        [sys.executable, "-c", "import json, sys; json.dump(sys.argv[2:], open(sys.argv[1], 'w'))",
         str(got), *hostile], str(capsules), ATTEMPT, nova=nova)
    assert (outcome.exit_code, outcome.evidence) == (0, evidence.CAPTURED)
    assert json.loads(got.read_text(encoding="utf-8")) == hostile
    assert not marker.exists()
    assert evidence.check(
        outcome.reference(ATTEMPT), str(capsules), **TASK, nova=nova) == evidence.VALID


def test_a_hostile_capsule_path_is_one_argument_of_the_lineage_export(tmp_path: Path) -> None:
    nova, calls = _stand_in(tmp_path)
    capsules, store = _roots(tmp_path)
    marker = tmp_path / "shell-ran"
    capsule = capsules / "--output=x; $(touch shell-ran)\n`id`" / RUN_ID
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: x\n", encoding="utf-8")
    assert receipts.record(ATTEMPT, str(capsule), str(capsules), str(store))
    lineage.correlate(str(store), str(capsules), **TASK, nova=nova)
    argv = json.loads(calls.read_text(encoding="utf-8"))
    assert argv[:4] == ["lineage", "emit-openlineage", str(capsule), "--output"]
    assert len(argv) == 5 and not marker.exists()


# -- paths and file names ------------------------------------------------------

PATHS = ["dots", "absolute", "long", "long-name", "nul", "control", "surrogate", "loop",
         "loop-above", "link-to-another-run", "link-out"]


def _bad_path(kind: str, tmp_path: Path, capsules: Path) -> str:
    """A capsule path that must not be read, most of them in the attempt's own directory."""
    own = capsules / ATTEMPT.directory_name() / "u"
    own.mkdir(parents=True, exist_ok=True)
    link = own / RUN_ID
    if kind == "loop":
        link.symlink_to(link)
    elif kind == "loop-above":
        (capsules / "loop").symlink_to(capsules / "loop")
        return str(capsules / "loop" / "u" / RUN_ID)
    elif kind == "link-to-another-run":
        link.symlink_to(_capsule(capsules, replace(ATTEMPT, dag_run_id="other")))
    elif kind == "link-out":
        link.symlink_to(_capsule(tmp_path / "outside"))
    elif kind == "dots":
        _capsule(tmp_path / "outside")
        return f"{own}/../../../outside/{ATTEMPT.directory_name()}/u/{RUN_ID}"
    else:
        return {
            "absolute": "/etc", "long": "x" * 5000, "long-name": f"{own}/{'x' * 300}",
            "nul": f"{own}/a\0b", "control": f"{own}/\n\x1b[2J", "surrogate": f"{own}/\ud800",
        }[kind]
    return str(link)


@pytest.mark.parametrize("kind", PATHS)
def test_a_bad_capsule_path_gets_a_state_and_never_passes(tmp_path: Path, kind: str) -> None:
    capsules, store = _roots(tmp_path)
    nova, calls = _stand_in(tmp_path)
    path = _bad_path(kind, tmp_path, capsules)
    reference = {**ATTEMPT.identity(), "capsule_dir": path, "archive": archive.ARCHIVED}
    state = evidence.check(reference, str(capsules), **TASK, nova=nova)
    assert state in (evidence.INVALID, evidence.MISSING)
    assert not calls.exists()  # nova is not even asked about it
    if kind == "link-to-another-run":
        return  # below the root, so the readers below may read it; the check above refuses it
    assert archive.confirm(reference, str(capsules)) == archive.UNKNOWN
    assert archive.persist(path, str(capsules)) == (archive.UNKNOWN, None)
    assert receipts.record(ATTEMPT, path, str(capsules), str(store)) is None
    assert list(store.iterdir()) == []


@pytest.mark.parametrize("kind", PATHS)
def test_one_receipt_with_a_bad_path_does_not_stop_a_report(tmp_path: Path, kind: str) -> None:
    capsules, store = _roots(tmp_path)
    nova, _ = _stand_in(tmp_path)
    good = replace(ATTEMPT, task_id="good")
    assert receipts.record(
        good, str(_capsule(capsules, good, run_id="GOOD")), str(capsules), str(store))
    # The receipt id does not cover the path, so an edited one is still read.
    written = receipts.record(
        ATTEMPT, str(_capsule(capsules, unique="first")), str(capsules), str(store))
    assert written is not None
    file = store / ATTEMPT.directory_name() / f"{written.receipt_id}.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    path = _bad_path(kind, tmp_path, capsules)
    file.write_text(json.dumps({**data, "capsule_path": path}), encoding="utf-8")

    run = {"dag_id": "d", "dag_run_id": "r"}
    states = [completeness.TaskState(name, -1, 1, "success") for name in ("good", "run")]
    report = completeness.evaluate(
        completeness.Policy(expected=frozenset({("good", -1), ("run", -1)})), states,
        str(capsules), str(store), **run, nova=nova)
    assert report.verdict == completeness.FAIL
    assert [e.task_id for e in report.evidence] == ["good"]
    (row,) = lineage.correlate(
        str(store), str(capsules), **TASK, expected_tries=[1], nova=nova).rows
    assert (row.state, row.events) == (lineage.UNKNOWN, ())
    joined = mlflow_join.join(str(store), str(capsules), [], **TASK, expected_tries=[1])
    assert [r.state == mlflow_join.JOINED for r in joined.rows] == [False]


def test_hostile_file_names_in_a_capsule_give_novafabrics_own_digest(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    names = ["-rf", "--help", "a\nb", "\x1b[2J", "..x", "...", "a\\b", "$(id)", "`id`; x", " ",
             "é\U0001f600", "x" * 255, "capsule.yaml "]
    for number, name in enumerate(names):
        (capsule / name).write_text(str(number), encoding="utf-8")
    receipt = receipts.record(ATTEMPT, str(capsule), str(capsules), str(store))
    assert receipt is not None and receipt.capsule_digest == nova_capsule_root(capsule)
    assert receipts.check_receipt(receipt, str(capsules)) == receipts.VERIFIED
    (capsule / names[0]).rename(capsule / "-rg")
    assert receipts.check_receipt(receipt, str(capsules)) == receipts.MISMATCH


def test_planted_entries_in_the_receipt_store_are_rejected_not_followed(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    receipt = receipts.record(ATTEMPT, str(_capsule(capsules)), str(capsules), str(store))
    assert receipt is not None
    directory = store / ATTEMPT.directory_name()
    (tmp_path / "secret").write_text("{}", encoding="utf-8")
    (directory / "link.json").symlink_to(tmp_path / "secret")
    (directory / "loop.json").symlink_to(directory / "loop.json")
    (directory / "folder.json").mkdir()
    os.mkfifo(directory / "pipe.json")  # opening it must not block
    (directory / "a\n\x1b[2J.json").write_text("{}", encoding="utf-8")
    (directory / f"{'x' * 250}.json").write_text("{}", encoding="utf-8")
    loaded = receipts.load(str(store), **TASK)
    assert (loaded.receipts, loaded.rejected) == ((receipt,), 6)


# -- fake tokens ---------------------------------------------------------------

# Made up, and in two pieces so that no secret scanner reads this file as a leak.
CONF = "glpat-" + "aB3dE5gH7jK9mN1pQ2rS"
PARAM = "sk-" + "ant-" + "A1b2C3d4" * 5
FLAG = "correct" + "horse9"
CONNECTION = "Pw" + "9xK2mQ7vL4"
ENVIRONMENT = "ghp" + "_" + "a1B2" * 9
TOKENS = {"conf": CONF, "param": PARAM, "flag": FLAG, "connection": CONNECTION,
          "environment": ENVIRONMENT}


@pytest.mark.parametrize("exit_code", [0, 3])
def test_fake_tokens_reach_the_command_and_no_evidence(
    operators: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, exit_code: int
) -> None:
    nova = _real_nova()
    capsules, store = _roots(tmp_path)
    url = f"postgres://user:{CONNECTION}@db.example.org/x"
    monkeypatch.setenv("AIRFLOW_CONN_DEMO", url)
    monkeypatch.setenv("DEMO_TOKEN", ENVIRONMENT)
    seen = tmp_path / "seen"
    program = (
        "import hashlib, os, sys\n"
        "got = [*sys.argv[2:], os.environ['AIRFLOW_CONN_DEMO'], os.environ['DEMO_TOKEN']]\n"
        "open(sys.argv[1], 'w').write(hashlib.sha256('|'.join(got).encode()).hexdigest())\n"
        # It prints all but the value of --password, which has no shape to go by.
        "print(got[0], got[1], *got[4:])\nprint(got[0], got[-1], file=sys.stderr)\n"
        f"raise SystemExit({exit_code})\n")
    arguments = [json.dumps({"token": CONF}), PARAM, "--password", FLAG, url]
    xcom: dict[str, Any] = {}
    operator = operators.NovaCaptureOperator(
        task_id="run", command=[sys.executable, "-c", program, str(seen)], arguments=arguments,
        capsule_root=str(capsules), receipt_root=str(store), nova_executable=nova)
    failure = ""
    with caplog.at_level(logging.DEBUG):
        try:
            operator.execute({"ti": _instance(ATTEMPT, xcom)})
        except operators.WorkloadFailedError as exc:
            failure = str(exc)
        (row,) = lineage.correlate(str(store), str(capsules), **TASK, nova=nova).rows
    assert bool(failure) == bool(exit_code)
    # The command itself got the real values, so the search below is not empty-handed.
    assert seen.read_text(encoding="utf-8") == hashlib.sha256(
        "|".join([*arguments, url, ENVIRONMENT]).encode()).hexdigest()
    assert row.state == lineage.MATCHED

    files = [p for root in (capsules, store) for p in root.rglob("*") if p.is_file()]
    capsule = Path(xcom[operators.XCOM_KEY]["capsule_dir"])
    assert b"[REDACTED" in (capsule / "outputs" / "stdout.txt").read_bytes()
    assert list(store.rglob("*.json"))
    texts = {str(p): p.read_bytes().decode("utf-8", "replace") for p in files} | {
        "xcom": json.dumps(xcom), "log": caplog.text, "error": failure,
        "events": json.dumps(row.events)}
    leaks = [(name, where) for name, token in TOKENS.items()
             for where, text in texts.items() if token in text]
    assert leaks == []


def test_an_uncaptured_command_with_tokens_logs_none_of_them(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        outcome = evidence.capture(
            [sys.executable, "-c", "import sys; print(sys.argv); raise SystemExit(4)", PARAM],
            str(tmp_path), ATTEMPT, nova=str(tmp_path / "no-nova"))
    assert (outcome.exit_code, outcome.evidence) == (4, evidence.UNAVAILABLE)
    assert "running uncaptured" in caplog.text and PARAM not in caplog.text
    assert PARAM not in json.dumps(outcome.reference(ATTEMPT))


# -- corrupted bundles and unsupported replay ----------------------------------


def _captured(tmp_path: Path, nova: str, command: list[str]) -> tuple[Path, Path]:
    """One attempt captured by the real ``nova``; the task check accepts its capsule."""
    capsules, _ = _roots(tmp_path)
    outcome = evidence.capture(command, str(capsules), ATTEMPT, nova=nova)
    assert (outcome.exit_code, outcome.evidence) == (0, evidence.CAPTURED)
    assert outcome.capsule_dir is not None
    assert evidence.check(
        outcome.reference(ATTEMPT), str(capsules), **TASK, nova=nova) == evidence.VALID
    return capsules, Path(outcome.capsule_dir)


def _run(*argv: str) -> tuple[int, str]:
    done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=120)
    said = done.stdout + done.stderr
    assert "Traceback" not in said
    return done.returncode, " ".join(said.split())


def _rewrite(bundle: Path, change: str) -> None:
    """Cut the bundle short, or write its ZIP again with a capsule file edited or dropped."""
    if change == "truncated":
        bundle.write_bytes(bundle.read_bytes()[: bundle.stat().st_size // 2])
        return
    if change == "not-a-zip":
        bundle.write_bytes(b"not a zip")
        return
    with zipfile.ZipFile(bundle) as source:
        members = {name: source.read(name) for name in source.namelist()}
    (target,) = [name for name in members if name.endswith("outputs/stdout.txt")]
    if change == "member-edited":
        members[target] = members[target].replace(b"kept", b"made")
    elif change == "member-removed":
        del members[target]
    with zipfile.ZipFile(bundle, "w") as sink:
        for name, data in members.items():
            sink.writestr(name, data)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("truncated", "not a readable ZIP"),
        ("not-a-zip", "not a readable ZIP"),
        ("member-edited", "outputs/stdout.txt differs from the digest"),
        ("member-removed", "outputs/stdout.txt is listed in the signed members statement but"),
    ],
)
def test_a_corrupted_evidence_bundle_of_an_attempt_does_not_verify(
    tmp_path: Path, change: str, reason: str
) -> None:
    nova = _real_nova()
    _, capsule = _captured(tmp_path, nova, [sys.executable, "-c", "print('kept')"])
    keys = tmp_path / "keys"
    keys.mkdir()
    private, public = generate_keypair(keys)
    bundle = tmp_path / "evidence.zip"
    code, said = _run(nova, "export-evidence", str(capsule), "--key", str(private),
                      "--output", str(bundle))
    assert code == 0, said
    verify = (nova, "verify", "--public-key", str(public), str(bundle))
    _rewrite(bundle, "repacked")  # writing the ZIP again is not what fails below
    code, said = _run(*verify)
    assert code == 0, said
    _rewrite(bundle, change)
    code, said = _run(*verify)
    assert code == 1 and reason in said, said


def test_an_attempt_that_replay_cannot_serve_is_refused_and_not_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nova = _real_nova()
    # A model call recorded without its response: no surface of mocked replay can serve it.
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_WIRE_RESPONSES", "off")
    runs = tmp_path / "runs"
    program = (
        "import httpx, sys\n"
        "open(sys.argv[1], 'a').write('ran\\n')\n"
        "answer = httpx.MockTransport(lambda request: httpx.Response(200, json={}))\n"
        "httpx.Client(transport=answer).post(\n"
        "    'http://127.0.0.1:11434/api/embed', json={'model': 'm', 'input': 'hi'})\n")
    _, capsule = _captured(tmp_path, nova, [sys.executable, "-c", program, str(runs)])
    for extra in ([], ["--dry-run"]):
        code, said = _run(nova, "replay", str(capsule), "--mode", "mocked",
                          "--output-dir", str(tmp_path / "replays"), *extra)
        assert code == 1, said
        assert "model call mocked replay cannot serve" in said, said
    assert runs.read_text(encoding="utf-8") == "ran\n"


def test_replay_of_a_shell_command_attempt_is_never_called_faithful(tmp_path: Path) -> None:
    nova = _real_nova()
    _, capsule = _captured(tmp_path, nova, ["/bin/sh", "-c", "echo kept"])
    code, said = _run(nova, "replay", str(capsule), "--mode", "mocked", "--require-faithful",
                      "--output-dir", str(tmp_path / "replays"))
    assert code == 4, said
    assert "not_compared" in said, said


# -- outage: nova itself -------------------------------------------------------


def _script(path: Path, body: str) -> str:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _marking(marker: Path) -> list[str]:
    """A command that adds a line to *marker* each time it runs, and exits 4."""
    program = "import sys; open(sys.argv[1], 'a').write('ran\\n'); raise SystemExit(4)"
    return [sys.executable, "-c", program, str(marker)]


def test_a_nova_that_cannot_be_started_runs_the_command_uncaptured(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capsules, _ = _roots(tmp_path)
    # As after an upgrade that removed the Python of NovaFabric's environment.
    nova = _script(tmp_path / "nova", f"#!{tmp_path}/no-such-python\n")
    marker = tmp_path / "runs"
    with caplog.at_level(logging.WARNING):
        outcome = evidence.capture(_marking(marker), str(capsules), ATTEMPT, nova=nova)
    assert (outcome.exit_code, outcome.evidence) == (4, evidence.UNAVAILABLE)
    assert outcome.capsule_dir is None
    assert marker.read_text(encoding="utf-8") == "ran\n"
    assert "running uncaptured" in caplog.text


def test_limit_a_nova_that_fails_before_the_command_fails_the_attempt(tmp_path: Path) -> None:
    capsules, _ = _roots(tmp_path)
    nova = _script(tmp_path / "nova", f"#!{sys.executable}\nraise SystemExit(9)\n")
    marker = tmp_path / "runs"
    outcome = evidence.capture(_marking(marker), str(capsules), ATTEMPT, nova=nova)
    # It cannot be told whether the command ran, so it is not started a second time.
    assert (outcome.exit_code, outcome.evidence) == (9, evidence.UNAVAILABLE)
    assert not marker.exists()


def test_a_check_that_hangs_is_unavailable_and_not_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules, _ = _roots(tmp_path)
    capsule = _capsule(capsules)
    nova = _script(tmp_path / "nova", f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    monkeypatch.setattr(evidence, "_CHECK_TIMEOUT_S", 0.5)
    reference = {**ATTEMPT.identity(), "capsule_dir": str(capsule)}
    assert evidence.check(reference, str(capsules), **TASK, nova=nova) == evidence.UNAVAILABLE


# -- invalid type and schema ---------------------------------------------------


@pytest.mark.parametrize(
    "reference",
    [None, [], "text", 3, {}, {"capsule_dir": 3}, {"try_number": "1"}, {"try_number": None},
     {"map_index": "-1"}, {"loop": 1}],
    ids=repr,
)
def test_a_reference_of_the_wrong_type_never_passes(tmp_path: Path, reference: object) -> None:
    capsules, _ = _roots(tmp_path)
    nova, calls = _stand_in(tmp_path)
    if isinstance(reference, dict) and reference and "capsule_dir" not in reference:
        good = {**ATTEMPT.identity(), "capsule_dir": str(_capsule(capsules))}
        reference = {**good, **reference}
    state = evidence.check(reference, str(capsules), **TASK, nova=nova)  # type: ignore[arg-type]
    assert state in (evidence.MISSING, evidence.MISMATCH, evidence.INVALID, evidence.UNKNOWN)
    assert not calls.exists()


def test_a_capsule_with_a_field_of_the_wrong_type_is_refused_by_nova(tmp_path: Path) -> None:
    nova = _real_nova()
    capsules, capsule = _captured(tmp_path, nova, [sys.executable, "-c", "pass"])
    manifest = capsule / "capsule.yaml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    manifest.chmod(0o600)
    manifest.write_text(yaml.safe_dump({**data, "run_id": ["not", "a", "text"]}), encoding="utf-8")
    reference = {**ATTEMPT.identity(), "capsule_dir": str(capsule)}
    assert evidence.check(reference, str(capsules), **TASK, nova=nova) == evidence.INVALID


def test_limit_an_edited_unsealed_capsule_passes_the_structural_check(tmp_path: Path) -> None:
    nova = _real_nova()
    capsules, capsule = _captured(tmp_path, nova, [sys.executable, "-c", "print('kept')"])
    reference = {**ATTEMPT.identity(), "capsule_dir": str(capsule)}
    output = capsule / "outputs" / "stdout.txt"
    output.chmod(0o600)
    output.write_text("made\n", encoding="utf-8")
    assert evidence.check(reference, str(capsules), **TASK, nova=nova) == evidence.VALID


# -- optional packages and static scan -----------------------------------------


def test_the_readers_need_nothing_but_the_standard_library() -> None:
    # -S leaves out site-packages: no Airflow, MLflow, OpenLineage or NovaFabric.
    program = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "from novafabric_airflow import archive, completeness, evidence, lineage\n"
        "from novafabric_airflow import mlflow_join, receipts, versions\n")
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", program],
        capture_output=True, text=True, check=False, timeout=60)
    assert done.returncode == 0, done.stderr


def test_the_static_security_rules_find_nothing_but_the_reviewed_kinds() -> None:
    # Reviewed: S101 one assert that states an invariant, S105 the verdict "PASS" read
    # as a password, S603 starting nova and the command from a list, without a shell.
    repo = SRC.parents[2]
    done = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--isolated", "--no-cache", "--select", "S",
         "--ignore", "S101,S105,S603", "--target-version", "py312", str(SRC),
         str(repo / "examples" / "airflow-dag")],
        capture_output=True, text=True, check=False, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
