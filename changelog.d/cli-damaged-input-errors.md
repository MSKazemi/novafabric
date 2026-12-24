---
section: Fixed
---

- **Four commands no longer report success, or print a traceback, for a damaged or missing input.**
  `nova export-blob` (experimental) refuses a `--capsule-dir` that is not a directory instead of
  signing an empty batch. `nova server usage reconcile` (experimental) refuses a `--capsule-dir`
  that is not a directory instead of measuring it as empty. `nova export-hipaa-proof` exits 1 and
  writes nothing when the directory has no readable capsule manifest. `nova redact` exits 2 with a
  short message when `capsule.yaml` is not YAML.
