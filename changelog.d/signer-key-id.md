---
section: Added
---

- **A signed envelope can be tied to a known signer** (experimental). `nova export-system-card --show-key-id`
  prints the id of the signing key on the signing host, and
  `nova verify-envelope --expected-key-id sha256:…` fails unless the verifying key has that id.
  A pass without the option shows that the content was signed with the given key, not who holds it.
