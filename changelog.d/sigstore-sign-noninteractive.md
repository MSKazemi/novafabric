---
section: Changed
---

- **The dashboard's Sigstore sign never starts a browser sign-in.**
  `POST /api/seal/sigstore/sign` now needs an ambient OIDC credential on the server (a CI or
  workload identity). Without one it answers **503** at once and names the `nova seal sign` command;
  nothing is sent to Sigstore. **If you relied on the sign-in page opening from a local dashboard,
  sign with `nova seal sign … --backend sigstore` instead**, which keeps the interactive flow.
  Signing no longer blocks other requests, one signing runs at a time (the same capsule is answered
  **409** until it ends, per server process), and after 60 seconds the answer is **504** (the signing may still complete;
  its bundle is then stored, so check the capsule's seal status before retrying). A server without
  the `sigstore` extra answers **501** instead of 500.
- **A Sigstore verification that could not run is no longer reported as invalid.** When the
  Sigstore trust root cannot be fetched or loaded, `nova verify --backend sigstore` prints
  `not verified: trust root unavailable` and exits **3** instead of reporting an invalid
  signature with exit 1, and `POST /api/seal/sigstore/verify` answers **503**.
- **The dashboard's Sigstore verify fetches nothing and no longer blocks other requests.**
  It uses Sigstore's offline mode (the cached trust root, else the one shipped with the
  package), runs one verification at a time and answers **504** after 30 seconds. Such a root
  can predate a key rotation: `nova verify --backend sigstore` fetches a fresh one.
