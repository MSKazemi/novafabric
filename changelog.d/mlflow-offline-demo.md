---
section: Added
---

- **Experimental: an offline MLflow demo.**
  [`examples/mlflow-demo/`](examples/mlflow-demo/README.md) captures two synthetic runs, diffs them
  and links them to a simulated MLflow, with an outage, a lost response, an altered tag, a tampered
  capsule and an imported OTLP trace. It runs from an installed package, needs no MLflow package or
  server, and exits 1 if a step is not as expected.
