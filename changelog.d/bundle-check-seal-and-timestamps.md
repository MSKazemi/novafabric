---
section: Added
---

- **The check without NovaFabric now covers the capsule's seal, the custody signature and
  timestamp tokens** (works today, for a bundle of one run). The commands also compare every
  digest in `manifest.json`, the statements and the seal, and print what they cannot check, such as
  `capsule.yaml` against the sealed manifest and the seal's log proof. A bundle from before v0.107.0
  answers `UNKNOWN`. Tests run them on bundles written by released versions
  ([guide](docs/verify-a-bundle-with-stock-tools.md)).
