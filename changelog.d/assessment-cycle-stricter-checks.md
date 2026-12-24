---
section: Security
---

- **A cycle comparison refuses more and escapes what it prints** (experimental). **Upgrade:**
  `nova diff --cycles` now needs `--bundle-key`; a `--public-key` key no longer counts for
  bundles. A bundle is refused when a run in it did not start and finish inside its cycle's
  `period_start` to `period_end`. Every signature on a cycle file is checked, as is the type of
  the signed statement. An expected third-party report without a digest is a gap. Text and
  `--json` output escape control characters. `sign_cycle` leaves unset fields out and refuses a
  manifest too large to read back. Cycle files signed earlier still read.
