---
section: Fixed
---

- **The documentation says what the server's size limits cover on a redaction.** The `--max-diff-*` limits hold
  one record file at a time (with `capsule.yaml` and `redaction-proof.json`). Files under `inputs/` and
  `outputs/` are scanned and masked whatever their size, so the limits do not bound how long a redaction takes.
  Behaviour is unchanged.
