---
section: Changed
---

- **The `nova verify` reference states how ZIP64 and the size cap fit together.** An evidence bundle over 1 GiB
  uncompressed or 100,000 members is refused with no override, `nova export` has no cap of its own, the layout check
  accepts the ZIP64 records `zipfile` writes, and the browser verifier refuses ZIP64 and bundles over 256 MiB. Documentation only.
