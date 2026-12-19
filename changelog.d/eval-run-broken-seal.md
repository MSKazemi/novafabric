---
section: Fixed
---
- `nova eval run` and `POST /api/eval/run` no longer report a pass for a capsule whose
  seal does not verify. The result has `passed: false` and names the reason in `notes`.
  The CLI exits `1`, and the API response has a new `findings` list (empty when the seal
  verifies or the capsule is unsealed).
