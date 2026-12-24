---
section: Added
---

- **`nova incident handover --cause` signs a cause as your claim** (experimental). `--cause-basis` is
  `hypothesis` (the default) or `supported`; `supported` needs `--cause-evidence` that names a bundle, a
  run in a bundle or a link of the same handover. Nothing tests the cause: `nova verify-envelope` prints
  its basis and "not checked". Without `--cause` the field `cause` stays `not_stated`.
- **An incident handover says whose words it holds** (experimental). A classification, run id, file name,
  link or a bundle signer's seal note can name a cause too. The signed `text_sources`, now in every
  handover, marks each such field `operator_asserted` or `bundle_signer_asserted`; `does_not_prove` and
  `nova verify-envelope` say that a cause named there is a claim. A line break in a run id or link can no
  longer print as a line of its own.
- **`nova incident handover` refuses a text that looks like a secret** (experimental). It scans the
  incident id, classification, run ids, bundle file names, seal notes and cause before it signs, and
  the error names the field, not the value. Only links were scanned before.
