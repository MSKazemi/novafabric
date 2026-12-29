"""From a failing MLflow trace to a replayed fix (experimental). MLflow is simulated.

    python examples/mlflow-trace-to-fix/run.py OUTPUT_DIR

Captures ``agent.py``, links the capsule to a run of a **simulated** MLflow, starts from
a trace of that run which a reviewer marked wrong, finds the capsule among it and one of a
correct run, keeps the verdict's provenance grade, replays it with the old and with the
fixed code, and runs ``check.py``. After the link it writes nothing to
MLflow, and it closes, merges and deploys nothing. Then it replays a second kind of bug,
``agent_error.py``, which ignores the error of a failed tool.

Writes ``OUTPUT_DIR/report.json``, and with ``handoff.py`` a draft pull request text.
All data is invented.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
SCHEMA = HERE / "no-second-refund.schema.json"
ERROR_SCHEMA = HERE / "no-refund-without-order.schema.json"
#: Where MLflow keeps the run that a trace belongs to.
SOURCE_RUN = "mlflow.sourceRun"
#: What a tracing tool might export about a run nobody captured. Invented.
SPAN = {
    "traceId": "0af7651916cd43dd8448eb211c80319c",
    "spanId": "b7ad6b7169203331",
    "name": "execute_tool read_order",
    "startTimeUnixNano": "1700000000000000000",
    "endTimeUnixNano": "1700000001000000000",
    "attributes": [
        {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
        {"key": "gen_ai.tool.name", "value": {"stringValue": "read_order"}},
    ],
}
OTLP_TRACE: dict[str, Any] = {
    "resourceSpans": [{"scopeSpans": [{"scope": {"name": "invented-tool"}, "spans": [SPAN]}]}]
}


def _nova(*args: object, level: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **({"NOVA_CAPTURE_LEVEL": level} if level else {})}
    return subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", *map(str, args)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _made(base: Path, done: subprocess.CompletedProcess[str]) -> Path:
    """The one capsule that the finished command wrote to *base*."""
    if done.returncode:
        raise RuntimeError(f"nova exited {done.returncode}: {(done.stdout + done.stderr)[-2000:]}")
    (capsule,) = [p for p in base.iterdir() if (p / "capsule.yaml").is_file()]
    return capsule


def _trace(run_id: str | None) -> SimpleNamespace:
    """The parts of an MLflow trace used here, with a reviewer's verdict: wrong."""
    verdict = SimpleNamespace(
        assessment_id="a-1",
        name="refund_is_correct",
        span_id=None,
        valid=True,
        rationale=None,
        source=SimpleNamespace(source_type="HUMAN", source_id="reviewer"),
        feedback=SimpleNamespace(value=False, error=None),
    )
    metadata = {SOURCE_RUN: run_id} if run_id else {}
    return SimpleNamespace(info=SimpleNamespace(trace_metadata=metadata, assessments=[verdict]))


def find_capsule(client: Any, trace_id: str, store: Path) -> Path | None:
    """The capsule in *store* that the trace's run is tagged with, or None.

    The tag is only a pointer that anyone with write access can change: compare it with
    the saved link receipt (``check_link``) before you rely on it.
    """
    from novafabric.interop.mlflow_link import TAG_CAPSULE_RUN_ID

    run_id = client.get_trace(trace_id).info.trace_metadata.get(SOURCE_RUN)
    if run_id is None:
        return None
    wanted = client.get_run(run_id).data.tags.get(TAG_CAPSULE_RUN_ID)
    # Compared with names that exist: a tag is never used as a path.
    return next((p for p in store.iterdir() if p.name == wanted), None)


def _replayed(
    recorded: Path, program: Path, sources: tuple[str, str], schema: Path, out: Path
) -> tuple[dict[str, Path], dict[str, Any]]:
    """Replay with the old, then with the fixed code at the same path, and check the three."""
    from check import check

    replays = {}
    for name, source in zip(("before", "after"), sources, strict=True):
        shutil.copy(HERE / source, program)
        done = _nova("replay", recorded, "--mode", "mocked", "--output-dir", out / name)
        replays[name] = _made(out / name, done)
    old, new = (HERE / source for source in sources)
    result: dict[str, Any] = check(
        recorded,
        replays["before"],
        replays["after"],
        before_source=old,
        after_source=new,
        schema=json.loads(schema.read_text(encoding="utf-8")),
    )
    return {"recorded": recorded, **replays}, result


def _tool_error(out: Path) -> dict[str, Any]:
    """The second kind of bug: the tool failed, and the agent carried on."""
    out.mkdir()
    program = out / "agent.py"
    shutil.copy(HERE / "agent_error.py", program)
    command = ("capture", "--output-dir", out / "capsules", "--", sys.executable, program)
    recorded = _made(out / "capsules", _nova(*command, level="forensic"))
    sources = ("agent_error.py", "agent_error_fixed.py")
    capsules, fix = _replayed(recorded, program, sources, ERROR_SCHEMA, out)
    return {"capsules": {k: str(v) for k, v in capsules.items()}, "fix": fix}


def _flow(out: Path) -> dict[str, Any]:
    """The example itself. Runs in the isolated child process that ``run`` starts."""
    sys.path.insert(0, str(HERE.parent / "mlflow-demo"))
    from simulated_mlflow import SimulatedMlflow

    from novafabric.interop.mlflow_link import check_link, link_run, write_receipt
    from novafabric.interop.mlflow_scores import score_receipt
    from novafabric.otel import ingest_otlp_json, write_ingest_capsule

    _nova("seal", "init").check_returncode()  # a local, self-asserted key
    program = out / "agent.py"  # the "deployed" program; a replay starts this same path
    store = out / "capsules"

    # Production: two runs are captured and each is linked to its MLflow run, first one of
    # correct code, so that the store holds a capsule that the trace must not lead to. Only
    # the forensic level keeps the tool results that a replay needs.
    client: Any = SimulatedMlflow()
    shutil.copy(HERE / "agent_fixed.py", program)
    command = ("capture", "--output-dir", out / "correct", "--", sys.executable, program)
    correct = _made(out / "correct", _nova(*command, level="forensic"))
    shutil.copy(HERE / "agent.py", program)
    command = ("capture", "--output-dir", store, "--", sys.executable, program)
    captured = _made(store, _nova(*command, level="forensic"))
    correct = Path(shutil.move(correct, store / correct.name))
    link_run(correct, client.add_run(), client=client, dry_run=False)
    mlflow_run = client.add_run()
    link = link_run(captured, mlflow_run, client=client, dry_run=False)
    write_receipt(link, out / "link-receipt.json", capsule_dir=captured)
    client.get_trace = {"tr-wrong": _trace(mlflow_run), "tr-not-captured": _trace(None)}.get

    # Investigation: from the trace somebody marked wrong to the capsule.
    recorded = find_capsule(client, "tr-wrong", store)
    if recorded is None:
        raise RuntimeError("the trace leads to no capsule")
    linked = check_link(link, recorded, client=client)
    receipt = score_receipt(recorded, "tr-wrong", client=client)
    (out / "score-receipt.json").write_text(receipt.model_dump_json(indent=2), encoding="utf-8")

    capsules, fix = _replayed(recorded, program, ("agent.py", "agent_fixed.py"), SCHEMA, out)
    paths = {name: str(path) for name, path in capsules.items()}
    (out / "capsules.json").write_text(json.dumps(paths) + "\n", encoding="utf-8")
    # The draft pull request text for a reviewer, from the same files. Nothing is sent.
    from handoff import from_run, write

    write(out, from_run(out))

    # A run known only from its trace has no program to start: replay refuses it.
    imported = write_ingest_capsule(ingest_otlp_json(OTLP_TRACE), out / "imported")
    refused = _nova("replay", imported, "--mode", "mocked", "--output-dir", out / "refused")

    return {
        "mlflow": "simulated",
        "trace": {
            "marked": {score.name: score.value for score in receipt.scores},
            "capsule_matches_link": linked.capsule_matches,
            "tag": linked.tag_state,
            "capsules_in_the_store": sum((p / "capsule.yaml").is_file() for p in store.iterdir()),
            # How far to trust the verdict that marked the run: MLflow said so, no more.
            "provenance": {score.name: score.grade for score in receipt.scores},
            "capsule_of_a_run_nobody_captured": find_capsule(client, "tr-not-captured", store),
        },
        "capsules": {k: str(v) for k, v in capsules.items()},
        "imported_trace": {
            "replay_exit_code": refused.returncode,
            "not_replayable": "CapsuleNotReplayable" in refused.stdout + refused.stderr,
        },
        "fix": fix,
        "tool_error": _tool_error(out / "tool-error"),
    }


def isolated_env(out: Path) -> dict[str, str]:
    """Nothing of the caller's NovaFabric state, MLflow settings or proxies."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("NOVA", "MLFLOW_", "OTEL_"))
        and not name.upper().endswith("_PROXY")
    }
    return {**env, "NOVAFABRIC_HOME": str(out / "home"), "NOVAFABRIC_SUGGEST": "0"}


def run(out: Path) -> dict[str, Any]:
    """Run the example once in the new directory *out* and return the report."""
    out = out.resolve()
    out.mkdir(parents=True)
    done = subprocess.run(
        [sys.executable, Path(__file__).resolve(), "--child", str(out)],
        env=isolated_env(out),
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"the example failed: {done.stderr[-4000:]}")
    report: dict[str, Any] = json.loads((out / "report.json").read_text(encoding="utf-8"))
    return report


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "--child":
        out = Path(argv[1])
        text = json.dumps(_flow(out), indent=2) + "\n"
        (out / "report.json").write_text(text, encoding="utf-8")
        return 0
    if len(argv) != 1:
        sys.stderr.write("usage: run.py OUTPUT_DIR (a directory that does not exist)\n")
        return 2
    report = run(Path(argv[0]))
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    fixes = (report["fix"], report["tool_error"]["fix"])
    return 0 if all(fix["fix_holds_on_the_recording"] for fix in fixes) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
