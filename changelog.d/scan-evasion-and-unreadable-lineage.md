---
section: Security
---

- **`nova mcp scan` and `nova mcp risk-report` now match text written with fullwidth or invisible
  characters.** A zero-width space or soft hyphen inside a phrase no longer gives a clean result.
- **A manifest file with a repeated key is no longer scanned** (exit 2). Before, a second `tools`
  key replaced the first and the report said "0 findings".
- **`nova dataset provenance-card --from-capsule` refuses a `lineage.jsonl` it cannot fully read**
  (exit 2). Before, unreadable lines were left out of the card, which could then be signed.
