---
section: Added
---

- **A separate workflow runs the real-library tests for Ray, MLflow and smolagents** (experimental).
  `optional-integrations.yml` runs weekly and on demand against the latest stable releases, fails
  if a selected test skips or none is selected, and is not a required check
  ([CI workflows](docs/ci.md)).
