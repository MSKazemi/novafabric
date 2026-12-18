---
section: Changed
---

- **Live streams of `nova serve`: single-use tickets and token re-checks** (experimental). The
  dashboard and the topology viewer open the event streams and WebSockets with a ticket from
  `POST /api/stream-ticket` (valid once, 30 s, one stream), so the token is not part of those URLs.
  An open event stream re-checks its issued token every 15 s
  (`NOVA_SERVE_STREAM_RECHECK_SECONDS`, at most 30) and ends when the token is revoked. See the
  [API reference](docs/api-reference.md#live-streams-tickets-and-token-re-checks).
  A newer dashboard connected to an older server says on the Runs list that live updates need
  server >= 0.114.0.
