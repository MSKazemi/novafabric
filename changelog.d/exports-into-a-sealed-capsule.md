---
section: Changed
---

- **No export adds a file to a sealed capsule by default.** A sealed capsule with a file its seal
  does not cover fails `nova verify --strict` and `nova evidence attest-replay`. For a sealed
  capsule, `nova export-aibom`, `nova export-hipaa-proof`, `nova export-c2pa`,
  `nova export-system-card`, `nova lineage export-prov`, `nova aibom generate` and
  `nova energy attest` now exit 2 and write nothing: name a path outside the capsule with
  `--output` (new on `nova energy attest`; in place of `nova aibom generate`, use
  `nova export-aibom --output`). `nova aibom generate --all` writes the other capsules and
  exits 1, and `POST /api/aibom/generate` answers 409. An `--output` that names a path inside a
  sealed capsule is still written, with one warning on stderr. `nova aibom status` counts a sealed
  capsule without an AI-BOM as sealed, not as missing. Unsealed capsules are unchanged. This
  replaces the 0.116.0 note that such exports make strict checks fail.
