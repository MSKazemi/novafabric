---
section: Fixed
---

- **`nova diff` no longer reads a field an imported record leaves out as a value** (experimental). This
  covers records from trace importers, OTLP ingest among them. Two imported records with no reply compared as two empty replies, so `--assert-no-regressions` passed on
  runs nothing was known about. A provider, model, request or reply that either source did not report is
  now not compared: the pair says `not reported by the source` and, with no other difference, the gate
  exits 2 ("cannot compare").
