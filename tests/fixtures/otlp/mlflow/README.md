# MLflow OTLP payloads

Recorded on 2026-12-24 from the OTLP/HTTP protobuf exporter of MLflow 3.19.0 with
[`generate.py`](generate.py), which says how to record them again. Each file is one request body as
received. All content is synthetic (`CANARY-*`); no model was called.

| File | Exported with |
|---|---|
| `genai-semconv.pb` | `MLFLOW_ENABLE_OTEL_GENAI_SEMCONV=true` |
| `mlflow-default.pb` | that variable unset (MLflow's default) |

They show what this MLflow release sends for these five spans. Other releases, span types and
autologging integrations can differ.
