---
section: Fixed
---

- **A file nested too deeply is reported, not a traceback** (works today). `nova lineage import` skips the capsule
  with such a `lineage.jsonl` line, with a warning, and goes on with the others; it used to stop the whole folder.
  `nova session verify-bundle` and `import` list such a `session-bundle.json` or `session.json` as a problem.
