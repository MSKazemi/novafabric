---
section: Fixed
---

- **A `nova backup create --include-keys` set no longer fails its own verification** when the signing
  key and certificate share a file name in two directories. The certificate is stored under a
  `cert_path-` prefix and the `keys` coverage row says so. Sets made before this fix with such a
  pair do not verify; create them again.
- **Backup now follows `NOVAFABRIC_SEAL_CONFIG`**, as capture does. The configuration, the keys it
  names (with `--include-keys`) and its local Merkle log were reported absent when it lived outside
  the home.
- **Backup coverage names what it could not take**: a configured key or certificate file that is not
  there (the `keys` row is `skipped`), other files under `<home>/keys` such as the evidence-signing
  key, a configured Merkle log other than the copy under the home, and `--include-keys` on a
  manifest-only set, which holds no keys.
