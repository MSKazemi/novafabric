"""MLflow + NovaFabric offline demo (experimental). No MLflow, no server, no network.

    python examples/mlflow-demo/run.py OUTPUT_DIR

Captures ``agent.py`` twice (baseline and regressed), seals, verifies and diffs
the capsules, then publishes and links them to a **simulated** MLflow, with an
outage, a lost response, an altered tag and a tampered copy. It also imports an
invented OTLP trace to set a natively captured capsule beside an imported one.

Writes ``OUTPUT_DIR/report.json``. All data is invented. Nothing is timed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
EXPERIMENT = "1"
NOT_RUN = (
    "mlflow_server",
    "mlflow_evaluate",
    "mlflow_tracing",
    "nova_serve",
    "installed_wheel",
    "performance_study",
)
# What a tracing tool might have recorded about the same kind of run. Invented.
OTLP_TRACE: dict[str, Any] = {
    "resourceSpans": [
        {
            "scopeSpans": [
                {
                    "spans": [
                        {
                            "traceId": "0af7651916cd43dd8448eb211c80319c",
                            "spanId": "b7ad6b7169203331",
                            "name": "execute_tool read_metric",
                            "startTimeUnixNano": "1700000000000000000",
                            "endTimeUnixNano": "1700000001000000000",
                            "attributes": [
                                {
                                    "key": "gen_ai.operation.name",
                                    "value": {"stringValue": "execute_tool"},
                                },
                                {
                                    "key": "gen_ai.tool.name",
                                    "value": {"stringValue": "read_metric"},
                                },
                            ],
                            "status": {"code": 1},
                        }
                    ]
                }
            ]
        }
    ]
}


def _nova(*args: object, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", *map(str, args)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _ok(done: subprocess.CompletedProcess[str]) -> str:
    if done.returncode:
        raise RuntimeError(f"nova exited {done.returncode}: {done.stderr[-2000:]}")
    return done.stdout


def _capture(out: Path, mode: str) -> Path:
    base = out / "capsules" / mode
    _ok(
        _nova(
            "capture", "--output-dir", base, "--", sys.executable, HERE / "agent.py",
            env={**os.environ, "AGENT_MODE": mode},
        )  # fmt: skip
    )
    (capsule,) = [p for p in base.iterdir() if (p / "capsule.yaml").is_file()]
    return capsule


def _verify(capsule: Path) -> dict[str, Any]:
    done = _nova("verify", "--json", capsule)
    result = json.loads(done.stdout)
    return {"exit_code": done.returncode, "sealed": result["sealed"], "valid": result["valid"]}


def _origin(capsule: Path) -> dict[str, Any]:
    """What the manifest says about how the capsule was made."""
    from novafabric import _bounded_yaml

    manifest = _bounded_yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    return {
        "capture_mode": manifest.get("capture_mode"),
        "capture_level": (manifest.get("metadata") or {}).get("capture_level"),
        "tool_call_count": manifest.get("tool_call_count"),
    }


def _flow(out: Path) -> dict[str, Any]:
    """The demo itself. Runs in the isolated child process that ``run`` starts."""
    from simulated_mlflow import SimulatedMlflow

    from novafabric.interop.mlflow_link import (
        TAG_CAPSULE_DIGEST,
        MlflowLinkError,
        check_link,
        link_run,
        write_receipt,
    )
    from novafabric.interop.mlflow_sync import publish_run
    from novafabric.otel import ingest_otlp_json, write_ingest_capsule

    _ok(_nova("seal", "init"))  # a local, self-asserted key under NOVAFABRIC_HOME
    baseline, regressed = _capture(out, "baseline"), _capture(out, "regressed")
    diff = json.loads(_ok(_nova("diff", "--json", baseline, regressed)))
    report: dict[str, Any] = {
        "mlflow": "simulated",
        "capsules": {"baseline": str(baseline), "regressed": str(regressed)},
        "verify": {"baseline": _verify(baseline), "regressed": _verify(regressed)},
        "decision": {
            name: (capsule / "outputs" / "stdout.txt").read_text("utf-8").strip()
            for name, capsule in (("baseline", baseline), ("regressed", regressed))
        },
        "diff": {
            "summary": diff["summary"],
            "changed_tools": [
                pair["tool_name"]
                for pair in diff["sections"]["tool_calls"]["pairs"]
                if pair["changed"]
            ],
        },
    }

    sim = SimulatedMlflow()

    # An existing run: link it. A dry run is the default.
    native_run = sim.add_run()
    preview = link_run(baseline, native_run, client=sim)
    linked = link_run(baseline, native_run, client=sim, dry_run=False)
    write_receipt(linked, out / "link-receipt.json", capsule_dir=baseline)
    report["link"] = {"dry_run": preview.status, "write": linked.status}

    # Outage: nothing is created, the capsule is unaffected, a later publish works.
    def publish(capsule: Path) -> str:
        return publish_run(
            capsule, experiment_id=EXPERIMENT, client=sim, dry_run=False
        ).status

    sim.down = True
    during = publish(regressed)
    after_outage = _verify(regressed)
    sim.down = False
    report["outage"] = {
        "publish_during": during,
        "capsule_valid_during": after_outage["valid"],
        "publish_after": publish(regressed),
        "publish_again": publish(regressed),
    }

    # Imported from OTLP: another capsule, of lower fidelity than a native capture.
    imported = write_ingest_capsule(ingest_otlp_json(OTLP_TRACE), out / "capsules" / "imported")
    sim.lose_next_create = True
    report["lost_response"] = {"first": publish(imported), "retry": publish(imported)}
    report["origin"] = {"native": _origin(baseline), "imported": _origin(imported)}
    report["mlflow_tags"] = {run_id: dict(run.data.tags) for run_id, run in sim.runs.items()}

    # Tamper, local: change the recorded output in a copy.
    tampered = out / "tampered"
    shutil.copytree(baseline, tampered)
    (tampered / "outputs" / "stdout.txt").write_text("page-oncall\n", encoding="utf-8")
    try:
        link_run(tampered, sim.add_run(), client=sim, dry_run=False)
        refused = False
    except MlflowLinkError:
        refused = True
    report["tampered_capsule"] = {"verify": _verify(tampered), "link_refused": refused}

    # Tamper, remote: anyone with write access can change an MLflow tag.
    sim.set_tag(native_run, TAG_CAPSULE_DIGEST, "sha256:" + "0" * 64)
    check = check_link(linked, baseline, client=sim)
    report["altered_tag"] = {
        "capsule_matches": check.capsule_matches,
        "tag_state": check.tag_state,
        "relink": link_run(baseline, native_run, client=sim, dry_run=False).status,
    }
    report["not_run"] = list(NOT_RUN)
    return report


def run(out: Path) -> dict[str, Any]:
    """Run the demo once in the new directory *out* and return the report."""
    out = out.resolve()
    out.mkdir(parents=True)
    # Nothing of the caller's NovaFabric state, MLflow settings or proxies.
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("NOVA", "MLFLOW_", "OTEL_"))
        and not name.upper().endswith("_PROXY")
    }
    env["NOVAFABRIC_HOME"] = str(out / "home")
    done = subprocess.run(
        [sys.executable, Path(__file__).resolve(), "--child", str(out)],
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"the demo failed: {done.stderr[-4000:]}")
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
    sys.stdout.write(json.dumps(run(Path(argv[0])), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
