---
section: Security
---
- **Every export that copies capsule files now applies the same redaction check as `export-blob`.**
  `nova session export`, `export-rocrate`, `export-rocrate-science`, `audit bundle` and
  `export-examiner bagit` refuse a capsule whose `redaction-proof.json` records `unsafe_skips`, is
  missing or unusable, or is not covered by its seal, and write nothing. `--allow-unsafe-skips`
  exports it anyway. The RO-Crate, audit-bundle and BagIt routes of `nova serve` answer `409`
  until the body holds `"allow_unsafe_skips": true`. A script that exports capsules without a
  redaction proof now needs the flag.
  The console's export panels cannot send that field yet: export such a capsule from the command line.
