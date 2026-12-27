---
section: Security
---

- **Role changes reach the registry the server reads** (experimental). Under
  `nova serve --db-path`, the dashboard role list, assign and revoke used the default registry, so
  a revoke answered 200 while the named file still granted the role. `nova server revoke-role
  --config` ignored the config's `db_path` in the same way. Both now use the named registry.
  `assign-role`, `list-scim-events` and `api-key create`, `list`, `revoke` and `rotate` also take
  `--config` and, without `--db-path`, use the server config's `db_path`. Each of these commands
  prints the registry it acts on, and where that came from, on stderr. After upgrading, check
  that each revoke you made this way took effect in the server's registry
  ([which registry](docs/cli-reference.md#which-registry-the-nova-server-admin-commands-change)).
