---
section: Changed
---

- **The spool writers now enforce a total-size bound (experimental).** `NovaPySpool` and
  `libnovaspool`'s `SpoolWrite` keep a spool directory under `NOVAFABRIC_SPOOL_MAX_MB` (default
  256 MiB), as `nova capture --emit-spool` already did. A full spool refuses the write with an
  error and counts it; unforwarded events are never removed. Rebuild `libnovaspool.so` to keep
  using the Go backend: an older library is replaced by the pure-Python writer.
