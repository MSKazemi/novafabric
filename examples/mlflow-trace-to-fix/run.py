"""From a failing MLflow trace to a replayed fix (experimental). MLflow is simulated.

    python examples/mlflow-trace-to-fix/run.py OUTPUT_DIR

Captures ``agent.py``, links the capsule to a run of a **simulated** MLflow, starts from
a trace of that run which a reviewer marked wrong, finds the capsule, replays it with the
old and with the fixed code, and runs ``check.py``. After the link it writes nothing to
MLflow, and it closes, merges and deploys nothing.

Writes ``OUTPUT_DIR/report.json``. All data is invented.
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


def _flow(out: Path) -> dict[str, Any]:
    """The example itself. Runs in the isolated child process that ``run`` starts."""
    sys.path.insert(0, str(HERE.parent / "mlflow-demo"))
    from check import check
    from simulated_mlflow import SimulatedMlflow

    from novafabric.interop.mlflow_link import check_link, link_run
    from novafabric.interop.mlflow_scores import score_receipt
    from novafabric.otel import ingest_otlp_json, write_ingest_capsule

    _nova("seal", "init").check_returncode()  # a local, self-asserted key
    program = out / "agent.py"  # the "deployed" program; a replay starts this same path
    store = out / "capsules"

    # Production: a run is captured and linked to its MLflow run. Only the forensic level
    # keeps the tool results that a replay needs.
    shutil.copy(HERE / "agent.py", program)
    command = ("capture", "--output-dir", store, "--", sys.executable, program)
    captured = _made(store, _nova(*command, level="forensic"))
    client: Any = SimulatedMlflow()
    mlflow_run = client.add_run()
    link = link_run(captured, mlflow_run, client=client, dry_run=False)
    client.get_trace = {"tr-wrong": _trace(mlflow_run), "tr-not-captured": _trace(None)}.get

    # Investigation: from the trace somebody marked wrong to the capsule.
    recorded = find_capsule(client, "tr-wrong", store)
    if recorded is None:
        raise RuntimeError("the trace leads to no capsule")
    linked = check_link(link, recorded, client=client)
    receipt = score_receipt(recorded, "tr-wrong", client=client)
    (out / "score-receipt.json").write_text(receipt.model_dump_json(indent=2), encoding="utf-8")

    # Replay with the old code, then with the fixed code at the same path.
    replays = {}
    for name, source in (("before", "agent.py"), ("after", "agent_fixed.py")):
        shutil.copy(HERE / source, program)
        done = _nova("replay", recorded, "--mode", "mocked", "--output-dir", out / name)
        replays[name] = _made(out / name, done)

    # A run known only from its trace has no program to start: replay refuses it.
    imported = write_ingest_capsule(ingest_otlp_json(OTLP_TRACE), out / "imported")
    refused = _nova("replay", imported, "--mode", "mocked", "--output-dir", out / "refused")

    return {
        "mlflow": "simulated",
        "trace": {
            "marked": {score.name: score.value for score in receipt.scores},
            "capsule_matches_link": linked.capsule_matches,
            "tag": linked.tag_state,
            "capsule_of_a_run_nobody_captured": find_capsule(client, "tr-not-captured", store),
        },
        "capsules": {"recorded": str(recorded), **{k: str(v) for k, v in replays.items()}},
        "imported_trace": {
            "replay_exit_code": refused.returncode,
            "not_replayable": "CapsuleNotReplayable" in refused.stdout + refused.stderr,
        },
        "fix": check(
            recorded,
            replays["before"],
            replays["after"],
            before_source=HERE / "agent.py",
            after_source=HERE / "agent_fixed.py",
            schema=json.loads(SCHEMA.read_text(encoding="utf-8")),
        ),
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
    return 0 if report["fix"]["fix_holds_on_the_recording"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
