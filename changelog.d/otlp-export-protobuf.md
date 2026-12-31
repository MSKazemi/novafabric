---
section: Added
---

- The OTLP export (`export_capsule`, `deliver_capsule`, `ExportQueue` and `export_to_mlflow`)
  takes `encoding="protobuf"` (experimental) for receivers that accept no JSON. It needs the
  `otlp` extra. JSON stays the default. Tested against a local fake receiver only.
