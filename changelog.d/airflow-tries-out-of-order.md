---
section: Fixed
---

- **The Airflow completeness gate no longer passes when the capsules of two tries were exchanged
  (experimental).** Both capsules still verified, because a sealed capsule does not name its try. The
  gate now compares their sealed start times and answers `UNKNOWN` with `tries_out_of_order` when a
  later try did not start later, which a wrong clock can also cause. New `receipts.tries_in_order` for
  callers that read receipts themselves. A capsule exchanged with one of another task is still not
  noticed.
