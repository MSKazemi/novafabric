"""The handoff of a fix to a reviewer: a draft pull request text with its references.

    python handoff.py OUTPUT_DIR [--issue ID] [--base COMMIT] [--head COMMIT] [--verify]

OUTPUT_DIR is what ``run.py`` wrote. Writes ``handoff.json`` and ``draft-pull-request.md``
there, from the capsules, the two saved receipts, the two source files and the expectation.
With ``--verify`` it writes nothing and compares the saved ``handoff.json`` with the files
as they are now. It contacts nothing, opens no pull request and closes no issue.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from novafabric import _bounded_yaml
from novafabric.capsule.comments import capsule_subject_digest
from novafabric.interop.mlflow_link import MlflowLinkError, check_link, read_receipt
from novafabric.interop.mlflow_scores import ScoreEntry, ScoreReceipt

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # for check.py, also when this file is imported

from check import check  # noqa: E402


class HandoffError(Exception):
    """The files do not belong together, so no handoff is written."""


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _capsule(capsule: Path) -> dict[str, str]:
    manifest = _bounded_yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    return {"run_id": manifest["run_id"], "digest": capsule_subject_digest(capsule)}


def _verdict(score: ScoreEntry) -> dict[str, Any]:
    """One assessment. A text verdict has no value here, only its keyed digest."""
    verdict: dict[str, Any] = {"name": score.name, "value": score.value, "grade": score.grade}
    if score.value_digest is not None:
        verdict["value_digest"] = score.value_digest
    return verdict


def _plain(value: object) -> str:
    """*value* as one line without backticks, safe inside the draft's code spans.

    Names and values come from the trace and the command line: a newline or a
    backtick in one could add a checkbox, an image or a mention to the draft.
    """
    return " ".join(str(value).split()).replace("`", "'")


def build_handoff(
    *,
    recorded: Path,
    before: Path,
    after: Path,
    link_receipt: Path,
    score_receipt: Path,
    before_source: Path,
    after_source: Path,
    schema_file: Path,
    issue_id: str | None = None,
    base_commit: str | None = None,
    head_commit: str | None = None,
) -> dict[str, Any]:
    """Every reference a reviewer needs, each one taken from the file it names.

    Raises :class:`HandoffError` when the receipts do not belong to the recorded capsule.
    """
    link = read_receipt(link_receipt)
    try:
        linked = check_link(link, recorded)
    except MlflowLinkError as exc:
        raise HandoffError(str(exc)) from exc
    if not linked.capsule_matches:
        raise HandoffError("the recorded capsule is not the one the link receipt names")
    scores = ScoreReceipt.model_validate_json(score_receipt.read_text(encoding="utf-8"))
    if (scores.capsule_run_id, scores.capsule_digest) != (
        link.capsule_run_id,
        link.capsule_digest,
    ):
        raise HandoffError("the score receipt and the link receipt name different capsules")

    schema = json.loads(schema_file.read_text(encoding="utf-8"))
    result = check(
        recorded,
        before,
        after,
        before_source=before_source,
        after_source=after_source,
        schema=schema,
    )
    if result["fix_holds_on_the_recording"]:
        status = "ready_for_human_review"
    elif not result["checks"]["recorded_run_fails"]:
        status = "no_failure_reproduced"  # the verdict that started this may be wrong
    else:
        status = "fix_not_shown"

    return {
        "status": status,
        "mlflow": {
            "issue_id": issue_id,
            "trace_id": scores.mlflow_trace_id,
            "run_id": link.mlflow_run_id,
        },
        "verdict": [_verdict(score) for score in scores.scores],
        "capsules": {
            "recorded": {**_capsule(recorded), "linked_digest": link.capsule_digest},
            "before": _capsule(before),
            "after": _capsule(after),
        },
        "code": {
            "base_commit": base_commit,
            "head_commit": head_commit,
            "before": {"file": before_source.name, "sha256": _sha256(before_source)},
            "after": {"file": after_source.name, "sha256": _sha256(after_source)},
        },
        "expectation": {"file": schema_file.name, "sha256": _sha256(schema_file)},
        "receipts": {
            "link": _sha256(link_receipt),
            "score": _sha256(score_receipt),
        },
        "check": result,
        "done_by_this_script": [],
    }


def draft_pull_request(handoff: dict[str, Any]) -> str:
    """The text of a draft pull request. Nothing is opened: a person decides."""
    mlflow, code = handoff["mlflow"], handoff["code"]
    lines = [
        "# Draft: fix for a run that was marked wrong",
        "",
        f"Status: `{_plain(handoff['status'])}`. Prepared from files; a person decides whether "
        "to open, merge or deploy it.",
        "",
        "## Where it came from",
        "",
    ]
    if mlflow["issue_id"]:
        lines.append(
            f"- MLflow issue `{_plain(mlflow['issue_id'])}` (not changed by this handoff)"
        )
    lines.append(
        f"- MLflow trace `{_plain(mlflow['trace_id'])}`, run `{_plain(mlflow['run_id'])}`"
    )
    for verdict in handoff["verdict"]:
        value = (
            f"value digest `{_plain(verdict['value_digest'])}`"
            if "value_digest" in verdict
            else f"= `{_plain(verdict['value'])}`"
        )
        lines.append(
            f"- Verdict `{_plain(verdict['name'])}` {value}, grade `{_plain(verdict['grade'])}`"
        )
    lines += ["", "## Evidence", ""]
    lines += [
        f"- {_plain(name)}: capsule `{_plain(c['run_id'])}`, `{_plain(c['digest'])}`"
        for name, c in handoff["capsules"].items()
    ]
    lines += [
        f"- code {name}: `{_plain(code[name]['file'])}` `{_plain(code[name]['sha256'])}`"
        for name in ("before", "after")
    ]
    lines += [f"- {name.replace('_', ' ')}: `{_plain(code[name])}`" for name in
              ("base_commit", "head_commit") if code[name]]  # fmt: skip
    expectation = handoff["expectation"]
    lines += [
        f"- expectation: `{_plain(expectation['file'])}` `{_plain(expectation['sha256'])}`",
        "",
        "## Checks",
        "",
    ]
    lines += [
        f"- [{'x' if held else ' '}] {_plain(name)}"
        for name, held in handoff["check"]["checks"].items()
    ]
    lines += ["", "## What this does not show", ""]
    lines += [f"- {_plain(limit)}" for limit in handoff["check"]["does_not_show"]]
    return "\n".join(lines) + "\n"


def differences(saved: Any, now: Any, at: str = "") -> list[str]:
    """The dotted names of the values that differ between two handoffs."""
    if isinstance(saved, dict) and isinstance(now, dict):
        return [
            name
            for key in sorted(set(saved) | set(now))
            for name in differences(saved.get(key), now.get(key), f"{at}.{key}" if at else key)
        ]
    return [] if saved == now else [at]


def from_run(out: Path, **named: str | None) -> dict[str, Any]:
    """The handoff of the run that ``run.py`` wrote to *out*."""
    report = json.loads((out / "capsules.json").read_text(encoding="utf-8"))
    return build_handoff(
        recorded=Path(report["recorded"]),
        before=Path(report["before"]),
        after=Path(report["after"]),
        link_receipt=out / "link-receipt.json",
        score_receipt=out / "score-receipt.json",
        before_source=HERE / "agent.py",
        after_source=HERE / "agent_fixed.py",
        schema_file=HERE / "no-second-refund.schema.json",
        **named,
    )


def write(out: Path, handoff: dict[str, Any]) -> None:
    (out / "handoff.json").write_text(json.dumps(handoff, indent=2) + "\n", encoding="utf-8")
    (out / "draft-pull-request.md").write_text(draft_pull_request(handoff), encoding="utf-8")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Draft pull request handoff; see the README.")
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--issue")
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    out: Path = args.output_dir
    try:
        saved = None
        if args.verify:
            saved = json.loads((out / "handoff.json").read_text(encoding="utf-8"))
            named = {
                "issue_id": saved["mlflow"]["issue_id"],
                "base_commit": saved["code"]["base_commit"],
                "head_commit": saved["code"]["head_commit"],
            }
        else:
            named = {"issue_id": args.issue, "base_commit": args.base, "head_commit": args.head}
        handoff = from_run(out, **named)
    except (
        HandoffError, MlflowLinkError, OSError, ValueError, KeyError, TypeError, yaml.YAMLError,
    ) as exc:
        sys.stderr.write(f"cannot hand off: {type(exc).__name__}: {exc}\n")
        return 2
    if saved is not None:
        stale = differences(saved, handoff)
        sys.stdout.write(json.dumps({"differs": stale}, indent=2) + "\n")
        return 1 if stale else 0
    write(out, handoff)
    sys.stdout.write(json.dumps(handoff, indent=2) + "\n")
    return 0 if handoff["status"] == "ready_for_human_review" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
