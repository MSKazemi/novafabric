---
section: Added
---

- **Collect a published release for an air gap, and check it offline** (experimental).
  `scripts/collect_airgap_release.py` puts one release's wheel, its locked dependencies, the Helm
  chart and, with `--with-images`, the Compose bundle and its images into one directory, each by
  the digest the signed release manifest or `uv.lock` gives. It signs nothing, and stops on a
  licence that is not permissive until you accept that package.
  `verify_airgap_release.py` now also checks such a directory's wheels against their pins and its
  manifest against the release's own, and `--manifest-sha256` refuses any other manifest. See
  [Air-gapped installation](docs/ops/air-gapped-install.md#9-collect-a-published-release-into-one-directory-experimental).
