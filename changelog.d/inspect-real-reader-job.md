---
section: Added
---

- **A test opens an exported Inspect log with the real Inspect reader** (experimental).
  `optional-integrations.yml` installs a pinned `inspect-ai` and compares sample count, scores,
  model, token usage and errors; it is not a required check ([CI workflows](docs/ci.md)).
