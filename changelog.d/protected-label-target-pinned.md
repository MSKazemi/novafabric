---
section: Security
---

- **A protected label keeps pointing at the content that was approved** (experimental). `nova
  unregister` (and `DELETE /api/assets/{name}/{version}` on `nova serve`) refuses a version that a
  protected label points at, also with `--force`, and registration refuses a version that such a
  label still points at after it was removed. To remove such a version, first move the label to
  another one with `nova label propose-move` and `nova label approve-move`.
