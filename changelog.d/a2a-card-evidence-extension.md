---
section: Added
---

- **An A2A Agent Card can point at an Evidence Bundle (experimental, Python API).**
  `novafabric.a2a.evidence_extension` builds an optional Agent Card extension that names a bundle by digest, with an
  optional public https address, and reads it back from an untrusted card. The entry is only a claim: nothing is
  fetched, and `verify_evidence_claim` needs the bundle and a signer key you already trust. See
  `docs/a2a-evidence-extension.md`.
