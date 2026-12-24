---
section: Changed
---

- **OTLP ingest writes each capsule a little faster** (experimental). `nova serve` now serialises the
  installed-package section of `env.lock` once and reuses that text while the section is
  unchanged. The file has the same bytes as before, and each capsule is still scanned, sealed and
  logged on its own. In an in-process run of 32 four-span traces on one 12-thread laptop with other
  work running (260 packages installed, no timestamp authority), median CPU time fell from about
  4.0 s to 3.1 s. The AWS figures in the user guide were not measured again.
