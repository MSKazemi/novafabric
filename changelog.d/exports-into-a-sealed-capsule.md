---
section: Changed
---

- **Writing an export into a sealed capsule makes it fail strict checks.** `nova export-aibom`,
  `nova export-hipaa-proof`, `nova export-c2pa`, `nova export-system-card` and
  `nova lineage export-prov` write into the capsule by default; `nova verify --strict` and
  `nova evidence attest-replay` then fail on it. Write these outside the capsule with `--output`.
  `nova energy attest` and `nova aibom generate` also write into the capsule and have no
  `--output`: move the added file out before those checks, or for an AI-BOM use
  `nova export-aibom --output`. Where the file is already sealed (the C2PA marker of
  `nova capture --mark-provenance`, job-level energy receipts), writing it again breaks the seal
  and `nova verify` fails: do not run `nova energy attest` on such a capsule.
