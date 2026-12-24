"""Runs MLflow's own evaluation for ``check.py`` with a deterministic scorer. No model.

``evaluate.py EXPERIMENT_ID`` prints ``{"right": trace id, "wrong": trace id}``.
"""

from __future__ import annotations

import json
import sys

import mlflow
from mlflow.genai.scorers import scorer


@scorer
def exact_match(outputs: str, expectations: dict[str, str]) -> bool:
    return outputs == expectations["answer"]


def main(experiment_id: str) -> None:
    mlflow.set_experiment(experiment_id=experiment_id)
    answers = {"right": "4", "wrong": "5"}
    traces = {}
    for name, answer in answers.items():
        result = mlflow.genai.evaluate(
            data=[{"inputs": {"question": "2 + 2"}, "outputs": answer,
                   "expectations": {"answer": "4"}}],
            scorers=[exact_match],
        )
        (traces[name],) = result.result_df["trace_id"]
    print(json.dumps(traces))


if __name__ == "__main__":
    main(sys.argv[1])
