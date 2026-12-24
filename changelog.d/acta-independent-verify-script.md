---
section: Added
---

- **A script checks a NovaFabric Acta receipt with a verifier NovaFabric did not write**
  (experimental). `scripts/acta_independent_verify.py` downloads the pinned `@veritasacta/verify`
  (Apache-2.0), and requires it to accept one receipt and to refuse a changed payload, signature or
  key identifier and another key. It is run by hand; no result is published yet
  ([guide](docs/acta-receipts.md#checking-with-another-verifier)).
