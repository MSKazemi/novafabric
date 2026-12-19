---
section: Fixed
---

- **The Evidence Bundle layout check accepts ZIP64 member fields.** It accepts the fields
  Python's `zipfile` writes for a large member or a member far into the archive, and refuses
  any other extra field. Rewriting a bundle to timestamp it no longer copies the old fields.
  `nova verify` and `nova serve` still refuse a bundle whose members total more than 1 GiB
  uncompressed, and the browser verifier reports ZIP64 member fields as not verified.
