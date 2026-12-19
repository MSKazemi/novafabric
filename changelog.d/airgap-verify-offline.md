---
section: Changed
---

- **The air-gap bundle's CI job now runs the offline verifier with no network.** It checks
  the good bundle and requires refusal of an extra, a missing and a corrupted member and
  of the wrong key. [The air-gapped install guide](docs/ops/air-gapped-install.md) also
  shows how to push the bundled Helm chart to a private OCI registry.
