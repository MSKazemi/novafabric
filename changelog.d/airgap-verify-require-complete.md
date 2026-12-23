---
section: Added
---

- **The air-gap bundle verifier can refuse an incomplete bundle** (experimental).
  `verify_airgap_bundle.py --require-complete` fails a validly signed bundle that lacks the
  NovaFabric wheel, the hashed requirements, `bundle-info.json`, `SHA256SUMS`, a container image,
  a Helm chart or the docs site, names each absent part and extracts nothing. Without the flag,
  partial bundles verify as before.
