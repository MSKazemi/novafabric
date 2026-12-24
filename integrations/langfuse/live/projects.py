"""Runs in NovaFabric's environment for ``check.py`` and prints JSON.

``projects.py CAPSULE TRACE_ID PROJECT_ID BOTH OURS THEIRS`` maps three score files
of two Langfuse projects, and says what was mapped when the project is named.
"""

from __future__ import annotations

import json
import sys

from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.scores import ScoreSource
from novafabric.interop.langfuse_scores import (
    EvaluatorBinding,
    LangfuseScoreImportError,
    LangfuseScoreResult,
    read_langfuse_scores,
)


def main(capsule: str, trace_id: str, project_id: str, *files: str) -> None:
    binding = EvaluatorBinding("nova-live-evaluator", "sha256:" + "c" * 64, source=ScoreSource.CODE)

    def read(file: str, project: str | None) -> LangfuseScoreResult:
        return read_langfuse_scores(
            file,
            subjects={("trace", trace_id): annotation_subject_digest(capsule)},
            evaluators={("two-projects", "API"): binding},
            project_id=project,
        )

    try:
        read(files[0], None)
        unnamed = "not refused"
    except LangfuseScoreImportError as exc:
        unnamed = str(exc)
    named = []
    for file in files:
        result = read(file, project_id)
        named.append({"values": [item.score.value for item in result.mapped],
                      "refused": [item.reason for item in result.unmapped]})
    print(json.dumps({"unnamed": unnamed, "named": named}))


if __name__ == "__main__":
    main(*sys.argv[1:])
