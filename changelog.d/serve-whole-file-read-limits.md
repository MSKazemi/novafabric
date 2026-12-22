---
section: Fixed
---

- **A shared server now limits the memory of routes that read a redaction proof or model calls whole.**
  `GET /api/runs/{run_id}/redaction-proof` and `/scan-secrets` answer 413 for a
  `redaction-proof.json` over the `--max-diff-bytes` or `--max-diff-values` limit (one nested too
  deeply is still a 422), and `POST /api/runs/{run_id}/verify` reports such a proof as unusable. When a run's
  `model-calls.jsonl` is over a read limit, `GET /api/cost/report` computes no total from the capsule
  files and says why, and the topology seed leaves out that run's model calls and lists it in
  `errors`. A local server has only the limits you set.
