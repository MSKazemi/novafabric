---
section: Fixed
---

- **`nova redact` no longer rewrites a sealed capsule.** `nova redact` and
  `POST /api/runs/{run_id}/redact` replaced `redaction-proof.json` (and any file they redacted) in
  place, so `nova verify` then failed. A capsule with a `.seal/` directory is now refused (exit `2`,
  HTTP `409`), and the dashboard disables its redact buttons for it. To redact one anyway, run
  `nova redact <capsule> --force-unseal --rationale <why>`: the seal is renamed, never deleted,
  `unseal-record.json` records who, when and why, the removed `evidence_digests` are kept beside the
  old seal, and `nova verify` reports the capsule as unsealed.
  Run summaries gain an optional `sealed` field.
