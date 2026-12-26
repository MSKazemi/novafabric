---
section: Fixed
---

- **The MLflow publish and link functions (experimental) tell MLflow's HTTP client to follow no
  redirect, and refuse Databricks.** This covers `publish_run`, `link_run` and `check_link`.
  `publish_run` and `link_run` raise `MlflowLinkError` when MLflow reports a redirect answer to one
  of their run calls; some other redirects end as a failure status, and `check_link` reports the
  tags as `unavailable`. If your `tracking_uri` is an `http://` address that a proxy redirects to
  `https://`, give the `https://` address. A `databricks` address, or a client whose `tracking_uri`
  is one, now raises. `link_run` writes its tags at once even when MLflow's asynchronous logging is on. A
  client or plugin that sends requests by other means is not covered: see
  [redirects](docs/integrations/mlflow.md#redirects-are-not-followed).
