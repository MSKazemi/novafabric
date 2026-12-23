---
section: Fixed
---

- **The AI-BOM exported with `--citations` now follows the CycloneDX 1.7 schema (works today).**
  The per-component `citations` key is replaced by an `externalReferences` entry of type
  `evidence`: the digest is in `hashes` and the log fields are in `properties`. A consumer that
  read the old opt-in keys (`citations[].content`, `.location`, `.evidence`) must update. A
  recorded digest that is not a SHA-256 is no longer written to `hashes`; it is kept in a
  `nova:recorded_*` property. `nova export-evidence --include-derived` accepts the digests at
  their new place.
