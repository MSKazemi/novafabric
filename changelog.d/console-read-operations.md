---
section: Added
---

- **Read operations for the console over HTTP (experimental, off by default).** `nova serve --experimental
  --console-read` mounts fourteen routes, `POST /api/console/read/<name>`, that answer what a command prints with
  `--json`: `nova label get`, `list`, `history` and `status`, `nova prompt get`, `history` and `diff`, `nova annotate
  queue list`, `nova eval score config list`, `nova pricing show`, `nova session list`, `nova view list`, `nova consent
  verify` and `nova hitl context verify` (the last two take the id of a run). They
  change nothing, take no path, need the `read` scope, and bound the request, the rows, the size and the time.
  Without the flag they are not mounted. The dashboard's Commands tab uses them for **Run on the server**. See
  `docs/api-reference.md`, "Console read operations".
