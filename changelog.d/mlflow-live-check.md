---
section: Added
---

- **A script to check the MLflow functions on a real MLflow server (experimental).**
  `integrations/mlflow/live/check.py` starts a pinned MLflow 3.19.0 on loopback, links, publishes,
  exports, imports and scores synthetic runs, reads them back through MLflow's REST API and prints
  `PASS` or `FAIL` per check, including a server that goes down and an answer that is lost. All 17
  checks passed on one Linux machine on 2026-12-24
  ([how to run it](integrations/mlflow/README.md)). A later check, from MLflow issues made by hand to
  replayed fixes, has not been run yet.
