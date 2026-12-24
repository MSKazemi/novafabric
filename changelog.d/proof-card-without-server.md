---
section: Added
---

- **The MLflow live check covers the offline proof card (experimental).**
  `integrations/mlflow/live/check.py` logs a [proof card](docs/integrations/proof-card.md) on a run,
  reads it back, stops the server and runs the card's command on a copy of the capsule, without the
  signing key. This check has not been run against a real MLflow yet; a test in the suite runs the
  card's command without MLflow.
