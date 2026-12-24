---
section: Security
---

- **Seal verification answers no longer name a server path or repeat library text** (works today).
  `POST /api/seal/{capsule_id}/verify` (`nova serve`) and `POST /v0/seal/{capsule_id}/verify` (`nova server`)
  quoted the full path of a promote CA bundle that cannot be used and of a capsule whose `capsule.yaml` cannot be
  read, and `POST /api/seal/sigstore/verify` quoted the Sigstore library's error. They now answer a fixed text with
  an error reference; verdicts, exit codes and status codes are unchanged. The full reason is in the server log, and
  the CLI still prints it.
