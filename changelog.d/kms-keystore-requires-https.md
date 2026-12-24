---
section: Security
---

- **The Go KMS keystore (`novaseal.NewKeystore`) refuses an `http://` endpoint.** The KMS answers with
  the private signing key, and an `http://` URL, or a redirect to one, fetched it in plaintext and
  without the mTLS client certificate, with no error. Both are now refused before the key is
  requested; `http://` still works on a loopback address, for tests. No NovaFabric binary uses this
  keystore yet. A Go program that does must set an `https://` endpoint.
