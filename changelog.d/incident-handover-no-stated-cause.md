---
section: Changed
---

- **An incident handover says whose words it holds** (experimental). It never stated a cause, but a
  classification, run id, file name, link or a bundle signer's seal note can name one. The signed
  `text_sources` now marks every such field `operator_asserted` or `bundle_signer_asserted`,
  `does_not_prove` says that a cause named there is a claim, and `nova verify-envelope` prints the
  same limit. A line break in a run id or link can no longer print as a line of its own.
