---
section: Added
---

- **`nova incident handover --cause` signs a cause as your claim** (experimental). `--cause-basis` is
  `hypothesis` (the default) or `supported`; `supported` needs `--cause-evidence` that names a bundle, a
  run in a bundle or a link of the same handover. Nothing tests the cause: `nova verify-envelope` prints
  its basis and "not checked". Without `--cause` a handover is unchanged.
- **`nova incident handover` refuses a text that looks like a secret** (experimental). It scans the
  incident id, classification, run ids, bundle file names, seal notes and cause before it signs, and
  the error names the field, not the value. Only links were scanned before.
