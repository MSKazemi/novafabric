---
section: Fixed
---

- **OTLP trace ingest reads a trace or span id the same in either hex case.** Ids that differed
  only in letter case were taken as different ones: one trace could become two capsules with
  `NOVA_OTLP_SPLIT_TRACES=1` or be marked `multiple_traces`, a present parent could be reported
  as `parent_span_missing`, and a repeated span was not reported.
