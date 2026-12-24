---
section: Fixed
---

- **A damaged facet block is no longer reported as never recorded** (experimental commands).
  `nova embodied` exits 1 on a `facets.embodied` that is not a mapping. `nova science receipt
  verify` and the science RO-Crate export refuse a damaged `reproducibility_receipt` instead of
  calling it absent or leaving it out of the crate. `nova insurance liability show`, and `--write`
  on the insurance commands, exit 2 on a damaged `facets.risk_transfer` and no longer overwrite it.
