---
section: Added
---

- **Experimental: an example from a failing MLflow trace to a replayed fix.**
  [`examples/mlflow-trace-to-fix/`](examples/mlflow-trace-to-fix/README.md) finds the capsule behind
  a trace that a reviewer marked wrong, replays it with the old and the fixed code, and checks offline
  that the failure came back, that the second replay ran other code and that it passes. It does so for
  a wrong answer and for a tool error that the agent ignored. MLflow is simulated. A passing replay does not show that production is fixed.
