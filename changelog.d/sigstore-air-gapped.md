---
section: Changed
---

- **`NOVA_CAPTURE_LEVEL=air_gapped` now stops every connection to the public Sigstore
  services.** Sigstore signing is refused (`nova seal sign --backend sigstore` exits 1, the
  dashboard route answers 503) and verification uses only an already cached trust root
  (otherwise it says the signature was not checked). `nova export-evidence --sigstore`,
  `nova seal approve` and `nova seal bypass` publish only to a private Rekor named in
  `NOVA_REKOR_URL`; `sigstore.dev`, `sigstage.dev` and unclear URLs are refused. The
  air-gap check matches host names; an alias or IP pointing at public Sigstore is the
  operator's responsibility. Other
  network calls are still not blocked.
