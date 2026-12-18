---
section: Added
---

- **The Helm chart is signed and attested from the next release (experimental).** `publish-chart.yml`
  signs the chart's OCI digest keyless with cosign and attests its build provenance, as the image
  is, and the post-publication release check verifies both for v0.115.0 and later. Earlier charts
  were published unsigned and are still checked against the tagged source only. No release has run
  the new steps yet, so whether cosign and GitHub accept an OCI chart this way is not yet shown.
  See [Release manifest](docs/release-manifest.md#signed-helm-chart-experimental).
