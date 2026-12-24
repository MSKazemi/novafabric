"""Check offline what the two Jobs left, and say what was not covered.

    python check_export.py DIR --key-file FILE    # DIR holds work/, logs/, objects.json, ca.crt.pem
    python check_export.py --list                 # only the list of what is not covered

Needs NovaFabric, but no cluster, server or network. FILE holds the made-up model key, which
must be nowhere in DIR. Exit status 0: every check passed. The list is printed either way.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from novafabric import _bounded_yaml
from novafabric.cli.main import app
from novafabric.evidence.completeness import compute_coverage

#: README.md has the same list; a test compares the two.
NOT_COVERED = (
    "a real model, a real MCP server, TLS and streaming answers",
    "`nova capture --runner kubernetes`, which still puts no hooks into the pod",
    "a pod that is restarted, evicted or out of memory (unit tests use a killed local process)",
    "OpenShift, its Security Context Constraints and random user IDs",
    "several nodes, a ReadWriteMany volume and a volume that is lost",
    "a workload that attacks the capture: it runs as the same user and can read the seal key",
    "who signed: the run makes the seal key itself, so a pass shows that files agree",
    "the name of the pod, node or image: the capsule does not record them",
)
#: What was asked and answered, as agent.py, call_model.sh and stand_ins.py spell it.
PRIVATE_TEXT = ("PRIVATE-PROMPT", "PRIVATE-ANSWER", "PRIVATE-ARGUMENT", "PRIVATE-RESULT")
#: The rights agent.py must report. The uid is any but 0.
RIGHTS = {
    "write_to_root": "EROFS",
    "service_account_token": False,
    "capabilities": 0,
    "no_new_privileges": True,
}


def _records(capsule: Path, stream: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capsule / stream).read_text("utf-8").splitlines()]


def _capsule(export: Path, job: str) -> Path:
    (manifest,) = (export / "work" / "capsules" / job).glob("*/capsule.yaml")
    return manifest.parent


def _wrong(what: str, found: object, wanted: object) -> list[str]:
    return [] if found == wanted else [f"{what}: {found!r}, expected {wanted!r}"]


def _nova_accepts(export: Path, capsule: Path) -> list[str]:
    problems = []
    for command in (
        ["validate", str(capsule)],
        ["verify", "--ca-bundle", str(export / "ca.crt.pem"), str(capsule)],
    ):
        run = CliRunner().invoke(app, command)
        # A stream line that is no JSON is only a warning there; in a fresh export it is damage.
        if run.exit_code != 0 or "not valid JSON" in run.output:
            tail = run.output.strip()[-300:]
            problems.append(f"nova {command[0]} {capsule.name}: exit {run.exit_code}: {tail}")
    return problems


def agent_problems(export: Path) -> list[str]:
    capsule = _capsule(export, "agent")
    manifest = _bounded_yaml.safe_load((capsule / "capsule.yaml").read_text("utf-8"))
    metadata = manifest.get("metadata") or {}
    hooks = str(metadata.get("wire_capture_hooks", "")).split(", ")
    found = (manifest["status"], manifest["model_call_count"], manifest["tool_call_count"])
    problems = _nova_accepts(export, capsule)
    problems += _wrong("agent: status, model calls, tool calls", found, ("success", 1, 1))
    problems += _wrong("agent: wire_capture", metadata.get("wire_capture"), None)
    problems += [f"agent: no {h} hook in {hooks}" for h in ("openai", "mcp") if h not in hooks]
    lost = (capsule / "capture-health.json").exists()
    problems += _wrong("agent: a record was lost", lost, False)
    # The capsule has what the log must not have, so a clean log is not an idle run.
    for stream, marks in {
        "model-calls.jsonl": PRIVATE_TEXT[:2], "tool-calls.jsonl": PRIVATE_TEXT[2:]
    }.items():
        text = json.dumps(_records(capsule, stream))
        problems += [f"agent: {stream} does not hold {m}" for m in marks if m not in text]
    return problems


def not_python_problems(export: Path) -> list[str]:
    capsule = _capsule(export, "not-python")
    manifest = _bounded_yaml.safe_load((capsule / "capsule.yaml").read_text("utf-8"))
    metadata = manifest.get("metadata") or {}
    found = (manifest["status"], manifest["model_call_count"], metadata.get("wire_capture"))
    problems = _nova_accepts(export, capsule)
    problems += _wrong(
        "not-python: status, model calls, wire_capture", found, ("success", 0, "not-reported")
    )
    if not compute_coverage(capsule, capsule.name).not_captured:
        problems.append("not-python: the coverage report does not name the gap")
    return problems


def cluster_problems(export: Path) -> list[str]:
    facts = json.loads((export / "work" / "facts.json").read_text("utf-8"))
    problems = _wrong("rights", {name: facts.get(name) for name in RIGHTS}, RIGHTS)
    if not facts["uid"]:
        problems.append("rights: the agent ran as root")
    # Not NovaFabric's own count: the services say how often they were called.
    model = (export / "logs" / "stand-ins-model.log").read_text("utf-8")
    tools = (export / "logs" / "stand-ins-tools.log").read_text("utf-8")
    problems += _wrong(
        "calls the stand-ins served (model, tool)",
        (model.count("served a model call"), tools.count("served a tool call")), (2, 1),
    )
    for job, line in {"agent": "Capsule written", "not-python": "Capsule written"}.items():
        if line not in (export / "logs" / f"{job}.log").read_text("utf-8"):
            problems.append(f"{job}.log is not the log of a finished capture")
    return problems


def leak_problems(export: Path, key: str) -> list[str]:
    if len(key) < 16:
        return ["the key file holds no usable key, so its absence shows nothing"]
    problems = []
    for path in sorted(p for p in export.rglob("*") if p.is_file()):
        data, name = path.read_bytes(), path.relative_to(export)
        if key.encode() in data:
            problems.append(f"the model key is in {name}")
        if name.parts[0] == "logs":
            problems += [f"{text} is in {name}" for text in PRIVATE_TEXT if text.encode() in data]
    return problems


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export", type=Path, nargs="?")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    problems: list[str] = []
    if not args.list:
        if args.export is None or args.key_file is None:
            parser.error("DIR and --key-file are needed")
        for part in (agent_problems, not_python_problems, cluster_problems):
            try:
                problems += part(args.export)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                problems.append(f"{part.__name__}: cannot be read: {type(exc).__name__}: {exc}")
        problems += leak_problems(args.export, args.key_file.read_text("utf-8").strip())
        for problem in problems:
            print(f"FAIL: {problem}")
        if not problems:
            print(
                "OK: the agent's model call and tool call are recorded, and the workload that is "
                "not Python says wire_capture: not-reported; both capsules validate and verify"
            )
    print("NOT COVERED by this check:")
    for item in NOT_COVERED:
        print(f"- {item}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
