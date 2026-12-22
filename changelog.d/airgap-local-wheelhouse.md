---
section: Added
---

- **`scripts/build_airgap_bundle.py --wheelhouse DIR` builds the air-gap bundle from local
  wheels (experimental).** No package index or pip configuration is consulted, and each
  wheel must match its `uv.lock` hash, so a missing or changed wheel fails the build. See
  [the air-gapped install guide](docs/ops/air-gapped-install.md).
