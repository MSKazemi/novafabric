---
section: Fixed
---

- **A `nova` command that needs an optional extra names it instead of printing a traceback (works
  today).** It prints one line with the install command and exits 1. `nova server assign-role`
  without the `server` extra no longer stores the role row before failing, and
  `novafabric.serve.create_app` without the `serve` extra raises an `ImportError` naming it.
