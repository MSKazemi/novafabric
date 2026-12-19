---
section: Changed
---

- **`NOVA_CAPTURE_LEVEL=air_gapped` now stops every connection to Sigstore and Rekor.** Sigstore
  signing is refused (`nova seal sign --backend sigstore` exits 1, the dashboard route answers
  503), verification uses only an already cached trust root (otherwise it says the signature was
  not checked), and nothing is published to Rekor by `nova export-evidence --sigstore`,
  `nova seal approve` or `nova seal bypass`, **including to a Rekor inside your network**. Other
  network calls are still not blocked.
