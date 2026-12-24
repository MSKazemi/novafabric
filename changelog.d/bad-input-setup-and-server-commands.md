---
section: Fixed
---

- **Setup, server and proxy commands refuse bad input instead of printing a traceback or going on
  without it** (works today). Upgrade step: a script that relied on any of these now gets a non-zero
  exit.
  - `nova server start` refuses an empty `--host` (it listened on every interface), an unknown
    `--backend` or `--log-format`, and a registry file that is not a SQLite database.
  - `nova serve` refuses a file as `--capsule-dir` and a directory as `--db-path`; both servers
    refuse an out-of-range `--port`.
  - `nova init` and `nova capture` refuse an empty `--home` / `--output-dir`.
  - `nova doctor` exits 2 for an option whose check was not asked for, such as `--db-path` without
    `--check-storage`; `nova events tail` exits 1 when no line of the log is an event record.
  - Zero or negative timeouts and batch sizes, and `nova mcp-proxy --upstream-url` without
    `--listen`, are refused.
