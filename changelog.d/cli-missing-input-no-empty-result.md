---
section: Fixed
---

- **More commands refuse a missing or unusable input instead of answering with an empty result**
  (works today). `export-model-independence`, `suggest-register`, `drift collect`, `insights`,
  `policy list`, `experiment list`, `view list`, `server api-key list`, `server list-scim-events`
  and `server usage export|reconcile` exit `2` when the named path does not exist, and no longer
  create a database there. An existing empty database or directory is still a success. A script that
  relied on a named path being created must create it first.
