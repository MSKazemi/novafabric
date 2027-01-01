---
section: Added
---

- **Experimental: which capsules share a trace id.**
  `novafabric.interop.trace_correlation.correlate` reads capsules and OTLP delivery receipts offline
  and lists repeated requests, capsules that state the same trace id, an export sent back as a new
  import, and deliveries that are unknown or may be duplicated. It lists and never joins: a trace id
  is the sender's, and no capsule records who sent it. Python API only; nothing new is stored in a
  capsule. See the [MLflow guide](docs/integrations/mlflow.md#what-capsules-and-deliveries-have-in-common).
