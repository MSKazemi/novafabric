"""What each store can answer after the incident, and whether the answer is right.

No Airflow, OpenLineage or NovaFabric import, and no judgement call: a reader turns a store
into :class:`Evidence`, the same functions answer every question from it, and :func:`score`
compares an answer with what the program itself wrote down. ``None`` means the store does not
say. The rules were fixed before any run.
"""

from __future__ import annotations

import json
import math
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CORRECT, WRONG, NO_ANSWER = "correct", "wrong", "no_answer"
#: Task id, map index (-1: not mapped), try number.
Attempt = tuple[str, int, int]
FACTS = "cmp-facts "
_EXIT = re.compile(r"(?:exit code|exit status|return code) (\d+)")
_ERROR = re.compile(r"error: [^\n\"]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Seen:
    """What a store holds about one attempt."""

    complete: bool = True
    """False when the store shows the attempt but not the end of its record."""
    exit_code: int | None = None
    output_sha256: frozenset[str] | None = None
    """Every file it wrote; None when the store does not know all of them."""
    written: frozenset[str] = frozenset()
    """The files the store does know, also when there may be more."""
    input_sha256: str | None = None
    error_line: str | None = None


@dataclass(frozen=True)
class Evidence:
    seen: dict[Attempt, Seen]
    listed: frozenset[Attempt] | None = None
    """Every attempt that ran, from a list kept apart from the records; None: no such list."""
    suspected: frozenset[Attempt] = frozenset()
    """Attempts that something else in the store shows to be missing."""


# -- the questions ---------------------------------------------------------------


def origin(evidence: Evidence, sha256: str) -> list[Attempt] | None:
    """Which attempts wrote this content. Empty: none of them did."""
    found = sorted(a for a, s in evidence.seen.items() if sha256 in s.written)
    if found:
        return found
    knows_all = bool(evidence.seen) and lost(evidence) == []
    if knows_all and all(s.output_sha256 is not None for s in evidence.seen.values()):
        return []
    return None


def lost(evidence: Evidence) -> list[Attempt] | None:
    """Which attempts have no complete record. Empty: every attempt has one."""
    missing = {a for a, s in evidence.seen.items() if not s.complete} | evidence.suspected
    last: dict[tuple[str, int], int] = defaultdict(int)
    for task, index, number in evidence.seen:
        last[task, index] = max(last[task, index], number)
    missing |= {(task, index, number) for (task, index), top in last.items()
                for number in range(1, top + 1) if (task, index, number) not in evidence.seen}
    if evidence.listed is not None:
        missing |= evidence.listed - evidence.seen.keys()
    if missing:
        return sorted(missing)
    return None if evidence.listed is None else []


def reason(evidence: Evidence, attempt: Attempt) -> str | None:
    """The program's own last error line."""
    seen = evidence.seen.get(attempt)
    return seen.error_line if seen else None


def retry_changed(evidence: Evidence, task: str) -> dict[str, Any]:
    """What differs between try 1 and try 2; each part on its own."""
    first, second = (evidence.seen.get((task, -1, n), Seen()) for n in (1, 2))

    def differ(old: object, new: object) -> bool | None:
        return None if old is None or new is None else old != new

    codes = [first.exit_code, second.exit_code]
    return {
        "exit_codes": None if None in codes else codes,
        "output": differ(first.output_sha256, second.output_sha256),
        "input": differ(first.input_sha256, second.input_sha256),
    }


def score(answer: object, truth: object) -> str:
    if answer is None:
        return NO_ANSWER
    return CORRECT if answer == truth else WRONG


def with_airflow(own: Evidence, airflow: Evidence) -> Evidence:
    """A store beside Airflow's own, which every deployment has.

    Airflow's list says which attempts ran. A fact comes from the store, else from Airflow.
    """
    joined = {}
    for attempt, mine in own.seen.items():
        theirs = airflow.seen.get(attempt, Seen())
        joined[attempt] = Seen(
            complete=mine.complete,
            exit_code=theirs.exit_code if mine.exit_code is None else mine.exit_code,
            output_sha256=(theirs.output_sha256 if mine.output_sha256 is None
                           else mine.output_sha256),
            written=mine.written | theirs.written,
            input_sha256=mine.input_sha256 or theirs.input_sha256,
            error_line=mine.error_line or theirs.error_line)
    return Evidence(joined, listed=airflow.listed, suspected=own.suspected)


# -- the truth ---------------------------------------------------------------------


def read_truth(path: Path) -> dict[Attempt, dict[str, Any]]:
    """The program's own account. The nth execution of a task instance is its try n."""
    counted: Counter[tuple[str, int]] = Counter()
    truth = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        key = (entry["task"], entry["index"])
        counted[key] += 1
        truth[(*key, counted[key])] = entry
    return truth


# -- the readers -------------------------------------------------------------------


def _facts(text: str) -> dict[str, Any]:
    """What the DAG author's own line in a task log says."""
    start = text.rfind(FACTS)
    if start < 0:
        return {}
    found, _ = json.JSONDecoder().raw_decode(text[start + len(FACTS):])
    return found if isinstance(found, dict) else {}


def _known(sha256: str | None) -> frozenset[str] | None:
    return frozenset({sha256}) if sha256 and _SHA256.fullmatch(sha256) else None


def _last_error(text: str) -> str | None:
    found = _ERROR.findall(text)
    return found[-1].strip() if found else None


def log_path(root: Path, attempt: Attempt) -> Path:
    """Airflow's documented default log file name, below the folder of the DAG run."""
    task, index, number = attempt
    folder = root / "logs" / f"task_id={task}"
    return (folder / f"map_index={index}" if index >= 0 else folder) / f"attempt={number}.log"


def _log_text(path: Path) -> str:
    """The messages of a task log, whose lines are JSON objects in Airflow 3."""
    messages = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            entry = line
        messages.append(str(entry.get("event", "")) if isinstance(entry, dict) else str(entry))
    return "\n".join(messages)


def read_airflow(root: Path) -> Evidence:
    """``api.json`` (what the REST API returned) and the task logs."""
    api = json.loads((root / "api.json").read_text(encoding="utf-8"))
    states = {(t["task_id"], t["map_index"], t["try_number"]): t["state"] for t in api["tries"]}
    logged = {
        (e["task_id"], -1 if e["map_index"] is None else e["map_index"], e["try_number"])
        for e in api["event_logs"]
        if e["event"] == "running" and e["task_id"] and e["try_number"]}
    seen = {}
    for attempt, state in states.items():
        path = log_path(root, attempt)
        text = _log_text(path) if path.is_file() else ""
        facts = _facts(text)
        codes = _EXIT.findall(text)
        code = facts.get("exit_code")
        if code is None:
            code = 0 if state == "success" else int(codes[-1]) if codes else None
        output = _known(facts.get("output_sha256"))
        seen[attempt] = Seen(
            complete=path.is_file(), exit_code=code, output_sha256=output,
            written=output or frozenset(), input_sha256=facts.get("input_sha256"),
            error_line=_last_error(text) if state != "success" else None)
    return Evidence(seen, listed=frozenset(states.keys() | logged))


def _place(event: dict[str, Any]) -> Attempt | None:
    facet = event["run"].get("facets", {}).get("airflow", {})
    ti, task = facet.get("taskInstance", {}), facet.get("task", {}).get("task_id")
    if task is None or ti.get("try_number") is None:
        return None
    index = ti.get("map_index")
    return task, -1 if index is None else index, ti["try_number"]


def _version(datasets: Iterable[dict[str, Any]]) -> str | None:
    versions = [d.get("facets", {}).get("version", {}).get("datasetVersion") for d in datasets]
    return versions[0] if len(versions) == 1 else None


def read_openlineage(root: Path) -> Evidence:
    """``events.ndjson``: every event of the DAG run, as the file transport wrote it."""
    events = [json.loads(line) for line in
              (root / "events.ndjson").read_text(encoding="utf-8").splitlines() if line.strip()]
    mine: dict[Attempt, list[dict[str, Any]]] = defaultdict(list)
    states: dict[str, str | None] | None = None
    for event in events:
        if (place := _place(event)) is not None:
            mine[place].append(event)
        facet = event["run"].get("facets", {}).get("airflowState")
        if facet is not None:
            states = facet.get("tasksState")
    seen: dict[Attempt, Seen] = {}
    ends: dict[Attempt, str | None] = {}
    indexes: dict[str, int] = {}
    for attempt, group in mine.items():
        kinds = {event["eventType"] for event in group}
        end = next((k for k in ("COMPLETE", "FAIL", "ABORT") if k in kinds), None)
        ends[attempt] = end
        errors = [e["run"]["facets"].get("errorMessage", {}) for e in group]
        text = "\n".join(str(e.get(k) or "") for e in errors for k in ("stackTrace", "message"))
        codes = _EXIT.findall(text)
        written = [v for e in group if (v := _version(e.get("outputs", [])))]
        read = [v for e in group if (v := _version(e.get("inputs", [])))]
        output = _known(written[-1]) if written else None
        seen[attempt] = Seen(
            complete=end is not None and "START" in kinds,
            exit_code=0 if end == "COMPLETE" else int(codes[-1]) if codes else None,
            output_sha256=output, written=output or frozenset(),
            input_sha256=read[-1] if read else None, error_line=_last_error(text))
        for event in group:
            count = event["run"]["facets"]["airflow"]["taskInstance"].get("expanded_ti_count")
            if count is not None:
                indexes[attempt[0]] = count
    if states is None:
        return Evidence(seen)
    # The last event of the DAG run names the state of every task. It has no try number and one
    # state for all indexes of a mapped task, whose number a task event may give.
    suspected: set[Attempt] = set()
    knows_all = True
    for task, state in states.items():
        placed = sorted(a for a in seen if a[0] == task)
        mapped = any(a[1] >= 0 for a in placed)
        if mapped and task not in indexes:
            knows_all = False
        elif mapped:
            here = {a[1] for a in placed}
            suspected |= {(task, i, 1) for i in range(indexes[task]) if i not in here}
        elif state in ("success", "failed"):
            top = placed[-1] if placed else (task, -1, 0)
            wanted = "COMPLETE" if state == "success" else "FAIL"
            if ends.get(top) not in (wanted, None) or not placed:
                suspected.add((task, -1, top[2] + 1))
    listed = frozenset(seen.keys() | suspected) if knows_all else None
    return Evidence(seen, listed=listed, suspected=frozenset(suspected))


def _scalar(manifest: str, key: str) -> str | None:
    found = re.search(rf"^{key}: (.+)$", manifest, re.M)
    return found.group(1).strip().strip("'\"") if found else None


def receipts_of(root: Path) -> list[tuple[Path, dict[str, Any]]]:
    return [(path, json.loads(path.read_text(encoding="utf-8")))
            for path in sorted((root / "receipts").rglob("*.json"))]


def read_novafabric(root: Path) -> Evidence:
    """The receipts, and the capsules they name. No list of attempts is in there."""
    seen = {}
    for _, receipt in receipts_of(root):
        attempt = (receipt["task_id"], receipt["map_index"], receipt["try_number"])
        capsule = root / "capsules" / receipt["capsule_path"]
        if not (capsule / "capsule.yaml").is_file():
            seen[attempt] = Seen(complete=False)
            continue
        manifest = (capsule / "capsule.yaml").read_text(encoding="utf-8")
        code = _scalar(manifest, "exit_code")
        effects_file = capsule / "file-effects.json"
        effects: dict[str, Any] = (
            json.loads(effects_file.read_text(encoding="utf-8"))
            if effects_file.is_file() else {"complete": False, "files": []})
        written = frozenset(f["sha256"].removeprefix("sha256:")
                            for f in effects["files"] if f.get("sha256"))
        stderr = capsule / "outputs" / "stderr.txt"
        seen[attempt] = Seen(
            exit_code=int(code) if code and code.lstrip("-").isdigit() else None,
            # It says "complete" only when it saw every program that could write.
            output_sha256=written if effects["complete"] else None, written=written,
            error_line=(_last_error(stderr.read_text(encoding="utf-8", errors="replace"))
                        if stderr.is_file() else None))
    return Evidence(seen)


READERS: dict[str, Callable[[Path], Evidence]] = {
    "airflow": read_airflow, "openlineage": read_openlineage, "novafabric": read_novafabric}


# -- damage, done to a copy of a store -----------------------------------------------


def _rewrite_events(root: Path, change: Callable[[dict[str, Any]], dict[str, Any] | None]) -> None:
    path = root / "events.ndjson"
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = [change(json.loads(line)) for line in lines if line.strip()]
    path.write_text("".join(json.dumps(e) + "\n" for e in kept if e is not None),
                    encoding="utf-8")


def _receipts_for(root: Path, attempt: Attempt) -> list[tuple[Path, dict[str, Any]]]:
    return [(p, r) for p, r in receipts_of(root)
            if (r["task_id"], r["map_index"], r["try_number"]) == attempt]


def cut(store: str, root: Path, attempt: Attempt) -> None:
    """The end of one attempt's record never arrived: log file, last event, or capsule."""
    if store == "airflow":
        log_path(root, attempt).unlink()
    elif store == "openlineage":
        ends = ("COMPLETE", "FAIL", "ABORT")
        _rewrite_events(root, lambda e: None if _place(e) == attempt and e["eventType"] in ends
                        else e)
    else:
        for _, receipt in _receipts_for(root, attempt):
            shutil.rmtree(root / "capsules" / receipt["capsule_path"])


def remove(store: str, root: Path, attempt: Attempt) -> None:
    """Everything that is filed under one attempt is gone."""
    if store == "airflow":
        log_path(root, attempt).unlink()
        path = root / "api.json"
        api = json.loads(path.read_text(encoding="utf-8"))
        for name in ("tries", "event_logs"):
            api[name] = [e for e in api[name] if attempt != (
                e["task_id"], -1 if e["map_index"] is None else e["map_index"], e["try_number"])]
        path.write_text(json.dumps(api), encoding="utf-8")
    elif store == "openlineage":
        _rewrite_events(root, lambda e: None if _place(e) == attempt else e)
    else:
        found = _receipts_for(root, attempt)
        cut(store, root, attempt)
        for path, _ in found:
            path.unlink()


def falsify(store: str, root: Path, attempt: Attempt) -> None:
    """A failed attempt is made to look like a success."""
    if store == "airflow":
        path = root / "api.json"
        api = json.loads(path.read_text(encoding="utf-8"))
        for entry in api["tries"]:
            if (entry["task_id"], entry["map_index"], entry["try_number"]) == attempt:
                entry["state"] = "success"
        path.write_text(json.dumps(api), encoding="utf-8")
    elif store == "openlineage":
        def change(event: dict[str, Any]) -> dict[str, Any]:
            if _place(event) == attempt and event["eventType"] == "FAIL":
                event["eventType"] = "COMPLETE"
                event["run"]["facets"].pop("errorMessage", None)
            return event

        _rewrite_events(root, change)
    else:
        for _, receipt in _receipts_for(root, attempt):
            path = root / "capsules" / receipt["capsule_path"] / "capsule.yaml"
            text = path.read_text(encoding="utf-8")
            path.chmod(0o600)
            path.write_text(re.sub(r"^exit_code: .+$", "exit_code: 0", text, flags=re.M),
                            encoding="utf-8")


def altered(store: str) -> bool | None:
    """Was the store changed after the fact, as far as a third party can check offline?

    Answered here for the stores that carry no signature or digest of their own records.
    ``run.py`` asks NovaFabric's through ``nova verify`` and the receipts.
    """
    if store == "novafabric":
        raise ValueError("ask nova verify")
    return None


# -- numbers ---------------------------------------------------------------------------


def percentile(values: Sequence[float], percent: float) -> float | None:
    """Nearest rank: always one of the values."""
    if not values:
        return None
    return sorted(values)[max(0, math.ceil(percent / 100 * len(values)) - 1)]


def median_interval(values: Sequence[float], level: float = 0.95) -> tuple[float, float] | None:
    """A distribution-free interval for the median, from two of the values (order statistics).

    The narrowest pair of ranks, the same distance from each end, whose coverage is at least
    *level*. It assumes independent samples, which runs on one machine are only roughly.
    None if there are too few samples for any pair to reach *level*.
    """
    ordered, count = sorted(values), len(values)
    below, rank = 0.0, 0
    # P(Binomial(count, 1/2) < rank + 1) on each side must stay within (1 - level) / 2.
    while rank < count // 2:
        below += math.comb(count, rank) / 2**count
        if 2 * below > 1 - level:
            break
        rank += 1
    if rank == 0:
        return None
    return ordered[rank - 1], ordered[count - rank]


def code_lines(source: str, name: str) -> int:
    """Lines of code between the ``# code: name`` and ``# end`` markers."""
    counting, total = False, 0
    for line in source.splitlines():
        text = line.strip()
        if text.startswith("# code: "):
            counting = text == f"# code: {name}"
        elif text == "# end":
            counting = False
        elif counting and text and not text.startswith("#"):
            total += 1
    return total


# -- one incident ------------------------------------------------------------------------


@dataclass
class Cell:
    question: str
    case: str
    store: str
    result: str
    answer: object = field(default=None)
    truth: object = field(default=None)


RETRY_1: Attempt = ("retry", -1, 1)
RETRY_2: Attempt = ("retry", -1, 2)


def preconditions(truth: dict[Attempt, dict[str, Any]]) -> list[str]:
    """What must have happened for the questions to have an answer."""
    wanted = {RETRY_1, RETRY_2, ("shell", -1, 1), ("mapped", 0, 1), ("mapped", 1, 1)}
    if truth.keys() != wanted:
        return [f"executions {sorted(truth)}, not {sorted(wanted)}"]
    first, second = truth[RETRY_1], truth[RETRY_2]
    problems = []
    if [first["exit_code"], second["exit_code"]] != [3, 0]:
        problems.append("try 1 did not fail, or try 2 did")
    if first["input_sha256"] == second["input_sha256"]:
        problems.append("the input was not repaired between the tries")
    if len({t["output_sha256"] for t in truth.values()}) != len(truth):
        problems.append("two executions wrote the same bytes")
    return problems


def ask(name: str, evidence: Evidence, truth: dict[Attempt, dict[str, Any]]) -> list[Cell]:
    """Every question that needs no damage."""
    cells = []

    def add(question: str, case: str, answer: object, right: object) -> None:
        cells.append(Cell(question, case, name, score(answer, right), answer, right))

    for case, attempt in (("failed try", RETRY_1), ("last try", RETRY_2),
                          ("written by a shell", ("shell", -1, 1)),
                          ("mapped task", ("mapped", 1, 1))):
        add("origin", case, origin(evidence, truth[attempt]["output_sha256"]), [attempt])
    add("origin", "written by nobody", origin(evidence, "0" * 64), [])
    add("reason", "failed try", reason(evidence, RETRY_1), truth[RETRY_1]["error_line"])
    for part, answer in retry_changed(evidence, "retry").items():
        add("retry changed", part, answer, [3, 0] if part == "exit_codes" else True)
    return cells


LOSSES: tuple[tuple[str, Callable[[str, Path, Attempt], None] | None, Attempt | None], ...] = (
    ("nothing lost", None, None),
    ("end of try 1", cut, RETRY_1), ("end of try 2", cut, RETRY_2),
    ("all of try 1", remove, RETRY_1), ("all of try 2", remove, RETRY_2),
    ("all of one index", remove, ("mapped", 1, 1)),
)


def ask_lost(label: str, store: str, root: Path, scratch: Path,
             airflow: Evidence | None = None) -> list[Cell]:
    """Damage copies of *root* and ask what is missing. *airflow* is the undamaged list."""
    cells = []
    for case, damage, attempt in LOSSES:
        copy = scratch / f"{label}-{case}".replace(" ", "-")
        shutil.copytree(root, copy)
        if damage is not None and attempt is not None:
            damage(store, copy, attempt)
        evidence = READERS[store](copy)
        answer = lost(evidence if airflow is None else with_airflow(evidence, airflow))
        truth = [] if attempt is None else [attempt]
        cells.append(Cell("lost", case, label, score(answer, truth), answer, truth))
        shutil.rmtree(copy)
    return cells


def table(cells: Sequence[Cell], stores: Sequence[str]) -> str:
    """Correct, wrong and unanswered per case, over all rounds."""
    counts: dict[tuple[str, str], dict[str, Counter[str]]] = {}
    for cell in cells:
        counts.setdefault((cell.question, cell.case), {}).setdefault(
            cell.store, Counter())[cell.result] += 1

    def text(counter: Counter[str] | None) -> str:
        if not counter:
            return "not asked"
        return ", ".join(f"{counter[r]} {r.replace('_', ' ')}"
                         for r in (CORRECT, WRONG, NO_ANSWER) if counter[r])

    rows = [f"| {q} | {c} | " + " | ".join(text(found.get(s)) for s in stores) + " |"
            for (q, c), found in counts.items()]
    return "\n".join([
        "| Question | Case | " + " | ".join(stores) + " |",
        "|---" * (len(stores) + 2) + "|", *rows, ""])


def jsonable(cell: Cell) -> dict[str, Any]:
    return dict(vars(cell))
