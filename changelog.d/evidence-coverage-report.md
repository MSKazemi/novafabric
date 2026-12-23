---
section: Added
---

- **`nova evidence completeness --coverage` reports what was observed and what stays unknown**
  (experimental). Each capsule stream reads `observed`, `missing`, `unsupported` or `unknown`; an
  OTLP import also states the spans seen, ingested and skipped. No state means complete, and the
  report is not signed.
