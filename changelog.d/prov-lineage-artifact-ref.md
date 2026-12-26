---
section: Fixed
---

- **A PROV export of a capsule whose lineage `artifact_ref` is not an object is refused with the line
  named**, instead of ending in an `AttributeError`. `nova lineage export-prov` (both formats) says
  which `lineage.jsonl` line and end it is and writes nothing; `POST /api/lineage/export-prov` answers
  422 with the same text instead of 500.
