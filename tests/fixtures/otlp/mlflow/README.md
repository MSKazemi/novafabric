# MLflow OTLP payloads

**These payloads are written by hand. They were not recorded from MLflow.** They follow the
attribute mapping read in the MLflow 3.19.0 source (`mlflow/tracing/processor/otel.py`,
`mlflow/tracing/export/genai_semconv/`). All content is synthetic (`CANARY-*`).

| File | Models an export with |
|---|---|
| `handwritten-genai-semconv.json` | `MLFLOW_ENABLE_OTEL_GENAI_SEMCONV=true` |
| `handwritten-mlflow-default.json` | that variable unset (MLflow's default) |

They prove how the ingest treats these attributes, not that MLflow sends them.
`generate.py` is meant to replace them with a recording; **it has not been run yet.**
