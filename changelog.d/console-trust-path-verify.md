---
section: Added
---

- **The server can run `trust-path verify` (experimental).** With `nova serve --experimental --console-read`,
  `POST /api/console/read/trust-path-verify` checks the trust path of one run against anchors sent as PEM public
  keys, and answers what `nova trust-path verify --json` prints. It takes no file path and writes nothing. The
  dashboard's form offers no **Run** for it. The dashboard API contract is now 1.11.
