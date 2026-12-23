---
section: Fixed
---

- **A shared server holds more routes to its read limits, and verifies evidence bundles in less memory.**
  `GET /api/runs/{run_id}/redaction-xray` and `/trust-radar`, `POST /api/runs/{run_id}/validate`,
  `GET /api/assure/{run_id}`, `POST /api/evidence/{run_id}` and the RO-Crate export now answer 413 for a
  `redaction-proof.json` over `--max-diff-bytes` or `--max-diff-values` (422 when it is nested too
  deeply). `GET /api/runs/{run_id}/forensics-timeline` answers 413 for a run over the run limits, and
  the RO-Crate export for files over `--max-diff-bytes`. A bundle whose redaction proof, `capsule.yaml` or seal envelope is over a limit
  is refused by `POST /api/evidence/{bundle_id}/verify` (413) and listed as not verified. A local
  server has only the limits you set.
- **Bundle verification and exports hash large capsule files a piece at a time.** `nova verify` and
  `nova serve` no longer hold the capsule copy of a bundle in memory to check it, and an export no
  longer holds a file the seal does not cover.
