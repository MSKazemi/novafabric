---
section: Fixed
---

- **One damaged capsule no longer stops `nova trend`.** A model-call file that is not UTF-8, is
  nested too deep or cannot be read ended the whole report with an error. The capsule is now
  skipped, counted in `skipped_count` and named in a warning, as `nova query` already did.
