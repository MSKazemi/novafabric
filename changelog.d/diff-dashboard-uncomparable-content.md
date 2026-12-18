---
section: Fixed
---

- **The dashboard said "no differences" for two runs whose content could not be compared.** When
  nothing was listed but the content of some calls could not be compared (keyed digests from another
  installation, or no digest), the aligned comparison and the N-run cards reported no differences,
  although `nova diff --assert-no-regressions` exits 2 for the same runs. They now say the comparison
  is incomplete.
