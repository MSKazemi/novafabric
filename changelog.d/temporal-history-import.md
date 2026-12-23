---
section: Added
---

- **`nova capsule import-temporal` turns an exported Temporal event history into a Run Capsule**
  (experimental, offline). Activities become tool-call records; payloads and failure messages are
  kept as keyed digests unless the capture level stores content. Unfinished activities and
  operations that are not imported are recorded, never reported as success. Restate and DBOS
  journals are not supported yet.
