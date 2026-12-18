---
section: Security
---

- **No export carries what a capsule's seal does not cover** (works today, 0.114.1).
  A sealed file edited after sealing now refuses every export, with no flag to waive it, and the
  HTTP routes answer `409`. This changes `export-annex-iv` and `export-nis2`, which wrote a report
  with the verified labels removed over such a capsule, and `export-hipaa-proof` and
  `euaiact export`, which did not check the seal. A file added after sealing is left out: an Evidence Bundle lists it
  with its digest in the signed run statement, a blob export names it inside the member the signed
  manifest pins, and `nova verify` prints the list. **Derived files written after sealing are no
  longer exported.** The seal is verified against the same `novaseal.yaml` profile
  `nova assure` loads, so a pinned signer CA applies to exports.
- A capsule sealed before per-file digests still exports and is recorded as such; `--strict` on
  `nova export-evidence` and `nova export-blob` refuses it.
- `nova scan-secrets` scans files added after sealing and reports edited sealed files as tampered;
  `--fail-on` does not exit 0 over a tampered file or an uncovered redaction proof.
  `nova trust-radar` names uncovered files and never reports `attested` over them.
