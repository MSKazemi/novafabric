---
section: Changed
---

- **A dashboard link works once, so bookmarked and copied links no longer sign in again.** This
  includes `/dashboard?token=…` and `/topology/?token=…` links, which now only have the token removed
  from the address bar. For another link, run `nova serve --new-link` (add `--topology` for the
  topology view, `--port` for another port) with the server's `NOVAFABRIC_HOME`, or paste the token
  into the connect form (experimental).
- **`?token=` no longer opens the live streams** of `nova serve` (`/api/runs/stream`,
  `/metrics/stream`, `/topology/stream`, `/api/tv5/ws`); it was deprecated in 0.114.0. Use a
  single-use stream ticket (`POST /api/stream-ticket`, then `?ticket=`), or send
  `Authorization: Bearer` from a client that can set headers.
- **`nova serve` no longer trusts `X-Forwarded-*` headers from `127.0.0.1` by default.** Behind a
  reverse proxy on the same host, set `FORWARDED_ALLOW_IPS=127.0.0.1`; without it, redirects use
  `http` and the session cookie of a TLS proxy is not marked `Secure`.
