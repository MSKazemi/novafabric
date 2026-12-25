---
section: Fixed
---

- The `nova serve` routes that show a run, its files and its records now hold the run directory they
  found until they have answered: when the directory is replaced, removed or made a link in the meantime,
  the answer is **409**. The run page lists `inputs/` and `outputs/` from that directory. The RO-Crate and
  evidence exports, the evidence cart export, the ledger status, the run lineage, AI-BOM generation and
  the routes that take a run as `capsule_path` hold it too: an evidence export of a run that changed
  publishes no bundle. So do the capsule comparison and compliance posture reports, and the ingest of one
  run, which indexes nothing from a directory that changed.
