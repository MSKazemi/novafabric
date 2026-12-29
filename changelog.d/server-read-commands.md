---
section: Added
---

- **Read-only server commands** (experimental). `nova server workspace list|show`,
  `nova server service-account list` and `nova server webhook list|deliveries` read a running server
  over HTTP with `--server`, print a table or `--json`, and change nothing. The server's role rules
  apply. A workspace-bound key is limited to its workspace only when the server enforces workspace
  bindings, which is off by default. A token sent over plain HTTP to another machine is warned about.
