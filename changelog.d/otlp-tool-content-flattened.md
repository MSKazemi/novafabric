---
section: Security
---

- **OTLP trace ingest keeps tool arguments and results that arrive as several attributes like whole
  ones.** By default only the type, item count, character count and keyed digest of each value are
  kept, under `otlp.content_withheld`; `NOVA_CAPTURE_LEVEL=forensic` and `air_gapped` still store the
  content, with a digest. Capsules ingested before do not change.
