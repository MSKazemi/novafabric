---
section: Security
---

- **The replay event stream of `novafabric server` re-checks its credential while it is open.**
  `GET /v0/replays/{replay_id}/events` now ends once a new request with the same credential
  would be refused: at once when the change is made through the same server process, and
  otherwise at the next re-check. With several workers or replicas, or a change made by the
  CLI, that is up to 15 seconds by default (`NOVA_SERVE_STREAM_RECHECK_SECONDS`, never more
  than 30).
- **The dashboard's Topology button never puts the token in a URL.** For a server on another
  origin the viewer asks the dashboard tab for the token, takes it only from a dashboard
  origin, and holds it in memory only, so keep the dashboard tab open to reload the viewer.
  Update the connected server as well: an older viewer does not ask, and Topology is then
  opened from that server's own dashboard.
