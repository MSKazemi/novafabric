---
section: Changed
---

- **The dashboard's Sigstore sign never starts a browser sign-in.**
  `POST /api/seal/sigstore/sign` now needs an ambient OIDC credential on the server (a CI or
  workload identity). Without one it answers **503** at once and names the `nova seal sign` command;
  nothing is sent to Sigstore. **If you relied on the sign-in page opening from a local dashboard,
  sign with `nova seal sign … --backend sigstore` instead**, which keeps the interactive flow.
  Signing no longer blocks other requests, one signing runs at a time (the same capsule is answered
  **409** until it ends), and after 60 seconds the answer is **504** (the signing may still complete;
  its bundle is then stored, so check the capsule's seal status before retrying). A server without
  the `sigstore` extra answers **501** instead of 500.
- **The dashboard's Sigstore verify fetches nothing and no longer blocks other requests.**
  `POST /api/seal/sigstore/verify` uses the cached Sigstore trust root of the server's user. Without
  one it answers **503**, saying that the signature was not judged: run
  `nova verify --backend sigstore` once as that user. It runs one verification at a time and answers
  **504** after 30 seconds.
