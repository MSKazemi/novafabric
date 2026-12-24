---
section: Security
---

- **`publish_run` no longer lets MLflow print the tracking address or report usage.** MLflow prints
  the address of a run when it ends, with the login if the `tracking_uri` holds one, and reports usage
  to the MLflow project when a run is created. `publish_run` turns both off while it writes and then
  puts your settings back. If you published with a login in the `tracking_uri`, check the job's saved
  output for it.
