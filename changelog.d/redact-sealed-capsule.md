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
  `nova verify` also reports a kept old seal that no record names as `UNSEALED (inconsistent)`.
  Run summaries gain optional `sealed` and `unsealed` fields, and the dashboard badges unsealed
  runs. `--mark-unsafe-skip` with `--strategy-override` or `--review` is now refused before
  anything is written: a re-scan issues new `finding_id`s, so it could not succeed.
