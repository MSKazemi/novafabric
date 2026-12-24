"""The user's side of MLflow issues, for ``check.py``: every issue is made by hand.

No detector is started and no model is asked. One command, one JSON answer on stdout::

    issues.py trace EXPERIMENT RUN_ID...   one trace in each run ("-": in no run); the trace ids
    issues.py open [[EXPERIMENT, NAME, [TRACE_ID...]]...]   one issue each; the issue ids
    issues.py find [[EXPERIMENT, ISSUE_ID]...]              the ids of each issue's traces
"""

import contextlib
import json
import sys

import mlflow
from mlflow.entities import AssessmentSource
from mlflow.entities.issue import IssueSeverity

REVIEWER = AssessmentSource(source_type="HUMAN", source_id="a-reviewer")


def trace(experiment: str, *run_ids: str) -> list[str]:
    mlflow.set_experiment(experiment_id=experiment)
    made = []
    for run_id in run_ids:
        inside = contextlib.nullcontext() if run_id == "-" else mlflow.start_run(run_id=run_id)
        with inside, mlflow.start_span("refund") as span:
            made.append(span.trace_id)
    mlflow.flush_trace_async_logging()
    return made


def open_issues(issues: str) -> list[str]:
    made = []
    for experiment, name, trace_ids in json.loads(issues):
        issue = mlflow.genai.create_issue(
            name, severity=IssueSeverity("high"), description="Written by hand for this check.",
            experiment_id=experiment)
        for trace_id in trace_ids:
            mlflow.log_issue(trace_id=trace_id, issue_id=issue.issue_id, issue_name=name,
                             source=REVIEWER)
        made.append(issue.issue_id)
    return made


def find(issues: str) -> list[list[str]]:
    return [
        sorted(found.info.trace_id for found in mlflow.search_traces(
            locations=[experiment], filter_string=f"issue.id = '{issue_id}'",
            return_type="list", include_spans=False))
        for experiment, issue_id in json.loads(issues)]


if __name__ == "__main__":
    action = {"trace": trace, "open": open_issues, "find": find}[sys.argv[1]]
    # MLflow may print too; the answer is the last line.
    print(json.dumps(action(*sys.argv[2:])))
