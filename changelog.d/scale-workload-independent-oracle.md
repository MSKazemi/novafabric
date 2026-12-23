---
section: Changed
---

- **The synthetic-workload oracle now checks seals and lineage rows itself.** `scripts/scale_workload.py`
  no longer uses NovaSeal's verifier or the lineage store to read them back: it verifies the DSSE
  signature under the workload's own certificate, compares the signed manifest and digests with the
  files, and reads the SQLite lineage table directly. The Merkle log is still checked by the
  `nova verify` read-back.
