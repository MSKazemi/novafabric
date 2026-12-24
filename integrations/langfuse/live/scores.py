"""Runs in NovaFabric's environment for ``check.py`` and prints JSON.

``scores.py CAPSULE TRACE_ID OBSERVATION_ID EXPORT CORE_EXPORT FIRST_PAGE`` reads and
imports the exported score file twice, as ``docs/integrations/langfuse.md`` documents,
and prints what was mapped and what the capsule's scores say after each import. The
other two files are only mapped.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.scores import Score, ScoreSource
from novafabric.interop.langfuse_scores import (
    EvaluatorBinding,
    LangfuseScoreResult,
    import_langfuse_scores,
    read_langfuse_scores,
)

NAMES = ("numeric", "numeric-observation", "categorical", "boolean-true", "boolean-false",
         "changed", "deleted")


def _row(score: Score) -> list[Any]:
    return [score.name, score.value, score.value_type.value, score.subject_kind, score.subject,
            score.external_ref, score.created_at]


def main(
    capsule: str, trace_id: str, observation_id: str, export: str, core: str, first_page: str
) -> None:
    (call,) = (Path(capsule) / "tool-calls.jsonl").read_text(encoding="utf-8").splitlines()
    subjects = {
        ("trace", trace_id): annotation_subject_digest(capsule),
        # A digest the capsule records for the call the observation shows.
        ("observation", observation_id):
            json.loads(call)["extensions"]["io.novafabric.result_digest"],
    }
    binding = EvaluatorBinding(
        evaluator_id="nova-live-evaluator",
        eval_card_digest="sha256:" + "c" * 64,
        source=ScoreSource.CODE,
        categories=frozenset({"polite"}),
    )

    def read(path: str) -> LangfuseScoreResult:
        return read_langfuse_scores(
            path, subjects=subjects, evaluators={(name, "API"): binding for name in NAMES})

    imports = []
    for _ in range(2):
        items = import_langfuse_scores(capsule, read(export))
        log = capsule_scores(capsule)
        imports.append({
            "items": {item.langfuse_id: [item.status, item.grade] for item in items},
            "log": {str(s.external_ref).removeprefix("langfuse:"): _row(s) for s in log},
            "lines": len(log)})
    result, page = read(export), read(first_page)
    print(json.dumps({
        "subjects": {kind: digest for (kind, _), digest in subjects.items()},
        "unmapped": [item.reason for item in result.unmapped],
        "mapped": {item.langfuse_id: [*_row(item.score), "comment" in item.not_carried]
                   for item in result.mapped},
        "imports": imports,
        "core_only": [item.reason for item in read(core).unmapped],
        "first_page": [len(page.mapped), page.more_pages]}))


if __name__ == "__main__":
    main(*sys.argv[1:])
