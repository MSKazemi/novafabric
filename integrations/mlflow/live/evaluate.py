"""Runs MLflow's own evaluation for ``check.py`` with a deterministic scorer. No model.

``evaluate.py EXPERIMENT_ID [ROWS]`` prints ``{"right": [trace ids], "wrong": [trace ids]}``,
with one trace per row (one row by default).
"""

from __future__ import annotations

import json
import sys

import mlflow
from mlflow.genai.scorers import scorer


@scorer
def exact_match(outputs: str, expectations: dict[str, str]) -> bool:
    return outputs == expectations["answer"]


def main(experiment_id: str, rows: int = 1) -> None:
    mlflow.set_experiment(experiment_id=experiment_id)
    answers = {"right": "4", "wrong": "5"}
    traces = {}
    for name, answer in answers.items():
        result = mlflow.genai.evaluate(
            data=[{"inputs": {"question": "2 + 2", "row": row}, "outputs": answer,
                   "expectations": {"answer": "4"}} for row in range(rows)],
            scorers=[exact_match],
        )
        traces[name] = list(result.result_df["trace_id"])
    print(json.dumps(traces))


if __name__ == "__main__":
    main(sys.argv[1], *map(int, sys.argv[2:3]))
