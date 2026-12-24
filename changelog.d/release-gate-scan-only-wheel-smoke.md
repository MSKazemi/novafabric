---
section: Fixed
---

- **The release gate accepts a scan-only image run again.** A run of `release-image.yml` on `main`
  skips the built-wheel smoke by design, and the gate read that skipped job as a failed
  `oci-candidate-scan`, so no release could pass it. Only that job, only when `skipped`, is now
  accepted; the publishing run on the tag still requires the smoke.
