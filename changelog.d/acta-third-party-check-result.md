---
section: Changed
---

- **The check of an Acta receipt with a verifier NovaFabric did not write has been run**
  (experimental). On 2026-12-26, on main at `32371c5cee6`, `@veritasacta/verify` release 0.11.1, which
  is by the draft's author, accepted the receipt and refused a changed payload, signature, `kid` and
  another key ([guide](docs/acta-receipts.md#checking-with-another-verifier)).
