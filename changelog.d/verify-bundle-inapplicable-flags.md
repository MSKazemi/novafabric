---
section: Fixed
---

- **`nova verify <bundle.zip>` no longer drops a flag and prints PASSED.** `--ca-bundle`,
  `--seal-config`, a `--backend` other than `local`, and `--crl-dir` or `--crl-strict` without
  `--tsa-ca-bundle`, do not apply to an Evidence Bundle and now exit 2. Remove them from scripts
  that verify bundles; pin the signer with `--public-key`. `NOVAFABRIC_SEAL_CONFIG` in the
  environment is not refused.
