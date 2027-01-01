#!/usr/bin/env python3
"""Run ``check.py`` once for each Python interpreter and write the version matrix.

Each interpreter gets its own work folder, so its environments are made for that Python.
The Airflow version is the one ``check.py`` installs; only the interpreter differs between
rows. A row says "passed" only when ``check.py`` exited 0, printed its ``PASS`` summary with
no failed check and wrote the versions it installed. Anything else is a failed row.

Writes ``matrix.json`` and ``matrix.md`` into ``--work``, and one log per interpreter.
Run it on a throwaway machine, like ``check.py``. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

CHECK = Path(__file__).resolve().parent / "check.py"
MAX_INTERPRETERS = 8
RUN_TIMEOUT_S = 3600
SUMMARY = re.compile(r"^(PASS|FAIL): (\d+) checks, (\d+) failed\b", re.MULTILINE)
#: The column, the environment in ``versions.json`` and the distribution read from it.
COLUMNS = (
    ("Airflow", "airflow-venv", "apache-airflow"),
    ("Task SDK", "airflow-venv", "apache-airflow-task-sdk"),
    ("Standard provider", "airflow-venv", "apache-airflow-providers-standard"),
    ("OpenLineage provider", "airflow-venv", "apache-airflow-providers-openlineage"),
    ("NovaFabric", "nova-venv", "novafabric"),
    ("MLflow", "mlflow-venv", "mlflow"),
)
#: Runs one command and writes what it prints to a log; returns the exit code.
Runner = Callable[[list[str], Path], int]


def run(command: list[str], log: Path) -> int:
    """Run *command*; its output goes to *log*. 124 when it takes over an hour."""
    with log.open("wb") as out:
        try:
            done = subprocess.run(  # noqa: S603 -- the interpreters the caller named
                command, stdout=out, stderr=subprocess.STDOUT, timeout=RUN_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            out.write(b"\nmatrix.py: the run took too long and was stopped\n")
            return 124
        except OSError as exc:
            out.write(f"matrix.py: cannot start: {exc}\n".encode())
            return 127
    return done.returncode


def installed(work: Path) -> dict[str, Any] | None:
    """What ``check.py`` wrote to ``versions.json``, or None when it wrote nothing usable."""
    try:
        record = json.loads((work / "versions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("environments"), dict):
        return None
    return record


def row(interpreter: str, work: Path, exit_code: int, output: str) -> dict[str, Any]:
    """The result of one run. Versions that were not recorded stay ``None``."""
    record = installed(work)
    environments = record["environments"] if record else {}
    versions: dict[str, str | None] = {}
    for title, environment, name in COLUMNS:
        found = environments.get(environment)
        value = found.get(name) if isinstance(found, dict) else None
        versions[title] = value if isinstance(value, str) and value else None
    summaries = SUMMARY.findall(output)
    checks, failed = (int(summaries[-1][1]), int(summaries[-1][2])) if summaries else (None, None)
    passed = (
        exit_code == 0
        and bool(summaries)
        and summaries[-1][0] == "PASS"
        and failed == 0
        and bool(checks)
        and record is not None
        and all(versions.values())
    )
    python = record.get("python") if record else None
    return {
        "interpreter": interpreter,
        "python": python if isinstance(python, str) else None,
        "versions": versions,
        "exit_code": exit_code,
        "checks": checks,
        "failed": failed,
        "passed": passed,
    }


def _result(entry: dict[str, Any]) -> str:
    checks, failed = entry["checks"], entry["failed"]
    if entry["passed"]:
        return f"{checks} of {checks} passed"
    if checks is None:
        return f"no result (exit {entry['exit_code']})"
    if failed:
        # A failed set-up step is counted in *failed* too, so this is not "n of m".
        return f"{failed} failed, {checks} checks (exit {entry['exit_code']})"
    return f"not accepted (exit {entry['exit_code']})"


def markdown(rows: list[dict[str, Any]], day: str) -> str:
    """The table of the README, one row for each interpreter that was run."""
    titles = ["Python", *(title for title, _, _ in COLUMNS), "Live check", "Date"]
    lines = ["| " + " | ".join(titles) + " |", "|" + "---|" * len(titles)]
    for entry in rows:
        cells = [entry["python"] or entry["interpreter"]]
        cells += [entry["versions"][title] or "not recorded" for title, _, _ in COLUMNS]
        cells += [_result(entry), day]
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def matrix(
    interpreters: list[str],
    work: Path,
    *,
    nova_wheel: str | None = None,
    runner: Runner = run,
) -> list[dict[str, Any]]:
    """Run ``check.py`` under each of *interpreters*, one after the other."""
    rows = []
    for number, interpreter in enumerate(interpreters, start=1):
        folder = work / f"run-{number}"
        log = work / f"run-{number}.log"
        command = [interpreter, str(CHECK), "--work", str(folder)]
        if nova_wheel:
            command += ["--nova-wheel", nova_wheel]
        print(f"... {interpreter}: {log}", flush=True)
        exit_code = runner(command, log)
        output = log.read_text(encoding="utf-8", errors="replace")
        rows.append(row(interpreter, folder, exit_code, output))
    return rows


def main(argv: list[str] | None = None, runner: Runner = run) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--python", action="append", required=True, metavar="INTERPRETER",
                        help="a Python 3.12 or later; give it once for each version")
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-airflow-matrix",
                        help="new or empty folder on a disk")
    parser.add_argument("--nova-wheel", help="wheel to test; default: built from this checkout")
    args = parser.parse_args(argv)
    if len(args.python) > MAX_INTERPRETERS:
        parser.error(f"at most {MAX_INTERPRETERS} interpreters")
    found = [shutil.which(name) for name in args.python]
    missing = [name for name, path in zip(args.python, found, strict=True) if path is None]
    if missing:
        # Before any installation: a row that never ran must not look like a run.
        parser.error(f"not found: {', '.join(missing)}")
    work = args.work.resolve()
    if work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty; choose another --work")
    work.mkdir(parents=True, exist_ok=True)
    rows = matrix(
        [path for path in found if path], work, nova_wheel=args.nova_wheel, runner=runner
    )
    day = date.today().isoformat()
    (work / "matrix.json").write_text(
        json.dumps({"date": day, "rows": rows}, indent=1) + "\n", encoding="utf-8"
    )
    table = markdown(rows, day)
    (work / "matrix.md").write_text(table, encoding="utf-8")
    print(table, end="")
    return 0 if all(entry["passed"] for entry in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
