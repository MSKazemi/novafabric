---
section: Changed
---

- **Cross-origin dashboards are now opt-in (experimental).** `nova serve` no longer sends CORS
  headers by default, because the dashboard it serves needs none. If you run `npm run dev` in
  `ui/dashboard`, or connect one `nova serve` dashboard to another, start the server being
  connected to with `NOVAFABRIC_SERVE_DEV_CORS=1`. The server URL in the connect screen must
  otherwise be the address the page was opened on: `localhost` and `127.0.0.1` count as two
  addresses.
