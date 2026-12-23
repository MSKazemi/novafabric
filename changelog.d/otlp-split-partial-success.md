---
section: Fixed
---

- **A split OTLP trace request that lost a capsule now says so in the OTLP way.** With
  `NOVA_OTLP_SPLIT_TRACES=1` (experimental), a failed capsule write was reported only in
  `capsules[].write_error`, which an exporter does not read. The 200 answer now also carries
  `partialSuccess.rejectedSpans`.
