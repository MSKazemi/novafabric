---
section: Added
---

- **Read operations for the console over HTTP (experimental, off by default).** `nova serve --experimental
  --console-read` mounts routes, `POST /api/console/read/<name>`, that answer what a command prints with
  `--json`. There are sixty-six, those of the five notes on further operations included. The first thirty-two answer `nova label get`, `list`, `history` and `status`, `nova prompt get`, `history` and `diff`, `nova annotate
  queue list`, `nova eval score config list`, `nova pricing show`, `nova session list`, `nova view list`, `nova consent
  verify`, `nova hitl context verify`, `nova model chain verify`, `nova science lab verify`, `nova science
  receipt verify`, `nova embodied trajectory verify`, `nova science instrument show`, `nova science lab show`, `nova embodied odd show`, `nova embodied sim2real show`, `nova embodied sim2real verify`, `nova embodied teleop list`, `nova embodied timing show`, `nova safety control show`, `nova safety signal list`, `nova safety tripwire list`, `nova preservation reseal verify`,
  `nova preservation ltv verify`, `nova ledger status`, `nova pii status` (those that read one run take its id). They
  change nothing, take no path, and bound the request, the rows, the size and the time. Each needs the `read`
  scope, except `pii status`, which needs `admin`.
  Without the flag they are not mounted. The dashboard's Commands tab uses them for **Run on the server**. See
  `docs/api-reference.md`, "Console read operations".
