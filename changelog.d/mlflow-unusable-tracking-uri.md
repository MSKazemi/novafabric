---
section: Fixed
---

- **A tracking URI that MLflow rejects is now an `MlflowLinkError`.** For example `localhost:5000`
  without `http://` passed to `link_run` used to raise MLflow's own exception. The new error names
  the exception type and not the URI.
