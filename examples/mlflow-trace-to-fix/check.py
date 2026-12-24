"""Offline check of a fix: three capsules, two source files and one expectation.

    python check.py RECORDED BEFORE AFTER --before-source OLD.py --after-source NEW.py \\
        --schema EXPECTATION.json

RECORDED is the captured failing run, BEFORE and AFTER its mocked replays with the old
and the new code. Needs no MLflow, server or network and runs none of the code. Exit 0
if every check holds, 1 if one does not, 2 if something could not be read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml
from novafabric.eval.offline import run_contract

STDOUT = "outputs/stdout.txt"
DOES_NOT_SHOW = (
    "that production is fixed: one recorded input was replayed, with recorded tool results",
    "that the expectation is right: a person wrote it",
    "which code ran, beyond the one file that the program names in its own output",
    "who made the capsules: the seal key is whatever key this machine holds",
)


def _seal_ok(capsule: Path) -> bool:
    done = subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", "verify", "--json", str(capsule)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if done.returncode:
        return False
    result = json.loads(done.stdout)
    return result["sealed"] is True and result["valid"] is True


def _yaml(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = _bounded_yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def _code(capsule: Path) -> Any:
    return json.loads((capsule / STDOUT).read_text(encoding="utf-8"))["code"]


def _sha256(source: Path) -> str:
    return "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest()


def _passes(capsule: Path, schema: dict[str, Any]) -> bool:
    # The same check as: nova eval offline --check contract --records-file outputs/stdout.txt
    score = run_contract(capsule, schema, records_file=STDOUT, require_evidence=True)
    return score.value == 1.0


def _only_recorded_answers(replay: Path) -> bool:
    """The replay ended well, asked for every recorded call and for nothing else."""
    result = _yaml(replay / "replay_result.yaml")
    every_call = all(
        result[f"{kind}_calls_mocked"] == result[f"{kind}_calls_available"]
        and result[f"{kind}_calls_unmatched"] == 0
        for kind in ("model", "tool")
    )
    return result["status"] == "success" and every_call and result["tool_calls_live"] == 0


def check(
    recorded: Path,
    before: Path,
    after: Path,
    *,
    before_source: Path,
    after_source: Path,
    schema: dict[str, Any],
) -> dict[str, Any]:
    """Every check by name, and ``fix_holds_on_the_recording`` when all are true."""
    run_id = _yaml(recorded / "capsule.yaml")["run_id"]
    replays = [_yaml(capsule / "capsule.yaml") for capsule in (before, after)]
    old, new = _sha256(before_source), _sha256(after_source)
    checks = {
        "seals_verify": all(_seal_ok(capsule) for capsule in (recorded, before, after)),
        "both_replay_the_recorded_run": all(
            (r.get("replay_mode"), r.get("replay_of_run_id")) == ("mocked", run_id)
            for r in replays
        ),
        "only_recorded_answers": all(_only_recorded_answers(c) for c in (before, after)),
        "recorded_run_fails": not _passes(recorded, schema),
        "before_repeats_the_failure": not _passes(before, schema)
        and _yaml(before / "replay_result.yaml")["fidelity"]["verdict"] == "faithful",
        "before_is_the_old_code": _code(recorded) == _code(before) == old,
        "after_is_the_new_code": _code(after) == new != old,
        "after_passes": _passes(after, schema),
    }
    return {
        "fix_holds_on_the_recording": all(checks.values()),
        "checks": checks,
        "does_not_show": list(DOES_NOT_SHOW),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline check of a fix; see the README.")
    for name in ("recorded", "before", "after"):
        parser.add_argument(name, type=Path)
    for option in ("--before-source", "--after-source", "--schema"):
        parser.add_argument(option, type=Path, required=True)
    args = parser.parse_args()
    try:
        report = check(
            args.recorded,
            args.before,
            args.after,
            before_source=args.before_source,
            after_source=args.after_source,
            schema=json.loads(args.schema.read_text(encoding="utf-8")),
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.stderr.write(f"cannot check: {type(exc).__name__}: {exc}\n")
        return 2
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0 if report["fix_holds_on_the_recording"] else 1


if __name__ == "__main__":
    sys.exit(main())
