---
section: Security
---

- **The air-gap bundle verifier accepts a key file only if it holds one ed25519 public key and nothing
  else, and prints that key's fingerprint.** `scripts/verify_airgap_bundle.py` and
  `novafabric.export_blob.airgap.verify_bundle` used one key of a file that held more, without saying
  which. Compare the printed `public key SHA-256` with the one from the build machine. A key file with
  comments or several keys is now refused: keep one key per file. Bring the new verifier across to your
  isolated hosts; it verifies existing bundles. See
  [Hand over the public key](docs/ops/air-gapped-install.md#82-verify-and-install-isolated-host).
