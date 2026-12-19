---
section: Changed
---

- **The release check compares the Helm chart's image with the signed image by digest
  (experimental).** `verify-release.yml` resolves every reference the chart renders to this
  project's image and fails unless it is the digest it verified, instead of comparing the version
  tag only. The published chart still names the image by tag.
