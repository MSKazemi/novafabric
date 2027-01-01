---
section: Security
---

- **The erasure queue gives a data subject's id to `admin` only.**
  `GET /api/compliance/erasure/status` returns the id in a receipt, and the text of the request's
  reason, as stored only to `admin`. Other scopes get the subject's hash prefix in place of the id, and
  a reason with addresses and credentials masked. `receipt_sha256` is still that of the stored receipt.
