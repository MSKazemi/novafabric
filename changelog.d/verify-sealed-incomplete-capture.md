---
section: Security
---

- **`nova verify` no longer passes a sealed capsule whose capture stopped part way.** A sealed
  manifest that still carries `metadata.capture_incomplete` now exits `1`, as the unsealed one
  already did: the text report prints `Capture finished: FAIL` and `incomplete capsule`, and
  `--json` gives `"valid": false, "capture_incomplete": true`. `POST /api/runs/{run_id}/verify`
  and the trust radar give the same verdict. `nova capture` itself seals only a finished
  manifest, and exports still judge the seal alone.
