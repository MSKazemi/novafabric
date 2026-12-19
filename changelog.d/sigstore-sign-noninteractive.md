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
- **`nova verify --backend sigstore` now exits 3, not 1, when the trust root is unavailable.**
  It prints `NOT CHECKED`: the signature was not judged, so it is no longer reported as
  invalid (a bad signature still exits 1). When the fetch fails but an earlier run cached a
  root, the command uses it and says so.
- **The dashboard's Sigstore verify uses the cached trust root and no longer blocks other
  requests.** It fetches a root only when there is none: one fetch for all who wait, logged as
  a warning with the host, and none with `NOVA_CAPTURE_LEVEL=air_gapped`. Without a root it answers
  **503** (not judged), after 30 seconds **504**. Run `nova verify --backend sigstore` as the
  server's user to refresh its cached root.
