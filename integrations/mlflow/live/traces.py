"""Make two traces of one MLflow run: one in its own experiment, one in another.

Arguments: the run id, its experiment id, the other experiment id.
"""

import sys

import mlflow
from mlflow.entities import SpanType
from mlflow.entities.trace_location import MlflowExperimentLocation

run_id, own, other = sys.argv[1:]
mlflow.set_experiment(experiment_id=own)
with mlflow.start_run(run_id=run_id):
    with mlflow.start_span("model", span_type=SpanType.LLM):
        pass
    with mlflow.start_span("tool", span_type=SpanType.TOOL):
        pass
    mlflow.tracing.set_destination(MlflowExperimentLocation(other))
    with mlflow.start_span("model", span_type=SpanType.CHAT_MODEL):
        pass
    mlflow.flush_trace_async_logging()
