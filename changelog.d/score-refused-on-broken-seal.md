---
section: Changed
---

- **A capsule whose seal does not verify now takes no score.** `POST /api/runs/{run_id}/scores`
  and `POST /v0/capsules/{run_id}/scores` answer 409 (`seal_invalid` on the latter), and
  `nova score submit` exits 2 with `seal_invalid`; `nova eval score add --capsule`, `nova eval
  offline --emit-score`, `nova eval import-inspect`, annotation submit and experiment runs refuse
  too. The message names the capsule directory and the reason code. `nova experiment run` still
  prints its result, then reports the scores it did not store and exits 2.
- **Reads of such a capsule say so.** `GET /api/runs/{run_id}` and `GET /v0/capsules/{run_id}`
  add `findings: [{"code": "seal_invalid", ...}]`, `nova eval score list` warns on stderr, and the
  HTML capsule view notes it. Capsules with a valid seal or none behave as before.
