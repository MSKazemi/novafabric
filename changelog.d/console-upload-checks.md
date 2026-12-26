---
section: Added
---

- **Ten checks of a file you hold can be run on the server (experimental).** With
  `nova serve --experimental --console-read`, an uploaded document is checked by the same code as
  `nova a2a-card verify`, `assure-alarm check`, `assure-impact report`, `assure-run check`, `passport verify`,
  `mcp card validate`, `eval dataset-version verify`, `replay-equivalence check`, `insurance sla verify` and
  `insurance coverage check`. The routes are `POST /api/console/read/<name>`; the files are size-capped, held in
  memory only and not logged, and each call is recorded in the dashboard audit log with the files' size and
  SHA-256. See [the API reference](docs/api-reference.md#checks-on-uploaded-files-experimental). The dashboard
  has no form for them yet.
- **`nova passport verify` and `nova mcp card validate` take `--json`.**
