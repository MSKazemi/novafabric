---
section: Fixed
---

- **Bad input to more commands is refused with a message, or no longer stops them.**
  `nova api-proxy` and `nova mcp-proxy` refuse a `--listen` host that cannot be a name (exit 2)
  instead of failing with a traceback, and `nova api-proxy` starts when the capsule path holds
  square brackets or bytes that are not UTF-8. `nova support-bundle` writes the bundle when a log
  file, a log directory or a variable has a name that is not UTF-8. `nova experiment run` names the
  `--dataset-name` option for a dataset file whose name is not UTF-8,
  instead of failing with a traceback.
  `nova migrate-to-postgres` prints database and log names as they are.
- **An empty value is no longer read as "use the default" or "match everything".** Exit 2 for
  `nova events tail --type ""`, `nova collector rebuild --nats-url ""`,
  `nova doctor --check-storage --backend ""` or `--postgres-dsn ""`,
  `nova server usage reconcile --capsule-dir ""` (it measured the current directory) and
  `nova server scim-map-group --config ""`.
