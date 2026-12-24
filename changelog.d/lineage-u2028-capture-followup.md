---
section: Fixed
---

- A U+2028 or U+2029 inside a JSON string no longer splits a JSONL record. Lineage edges
  and column facets are no longer lost at capture, and the file view, evaluation,
  compliance, PII, masking, retention and other readers read the whole record.
- `GET /api/lineage/time-travel/{ref}` accepts a bare `name@version` and reports
  `"known": false` for a ref that is not in the lineage graph; the dashboard says
  "Unknown ref" instead of showing an empty result.
- `nova kg build-provenance` (experimental) no longer fails SHACL validation on
  asset-to-asset edges.
