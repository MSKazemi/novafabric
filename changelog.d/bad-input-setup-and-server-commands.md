---
section: Fixed
---

- **Setup, server and proxy commands refuse bad input instead of printing a traceback or going on
  without it** (works today). Upgrade step: a script that relied on any of these now gets a non-zero
  exit.
  - `nova server start` refuses an empty `--host` (it listened on every interface), an unknown
    `--backend` or `--log-format`, and a registry file that is not a SQLite database. `server start`
    and `serve` refuse an out-of-range `--port`; `serve` also refuses a file as `--capsule-dir` and a
    directory as `--db-path`.
  - `nova init` and `nova capture` refuse an empty `--home` / `--output-dir` (it meant the current
    directory). `nova init` exits 1 when the existing signing key cannot be read.
  - `nova doctor` exits 2 for an option whose check was not asked for (`--db-path`, `--backend` and
    `--postgres-dsn` need `--check-storage`; `--capsules` and `--legacy` need `--recover`;
    `--server-config` needs `--check-server`), and for `--recover --capsules` naming no directory.
  - `nova events tail` exits 1 when no line of the log is an event record.
  - `nova migrate-to-postgres` explains a source that is not a file, is not a database or holds no
    tables (exit 2).
  - `nova collector rebuild`, `nova lineage consume`, `nova api-proxy` and `nova experiment run`
    report an unreachable broker, a bad directory or an empty `--target` in one line.
  - Zero or negative timeouts and batch sizes, a negative `--log-window-hours`, and
    `nova mcp-proxy --upstream-url` without `--listen` are refused.
