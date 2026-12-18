---
section: Security
---

- **The replay event stream of `novafabric server` re-checks its credential while it is open.**
  `GET /v0/replays/{replay_id}/events` ends within 15 seconds
  (`NOVA_SERVE_STREAM_RECHECK_SECONDS`, at most 30) once a new request with the same credential
  would be refused, and at once when the change is made through the same server process.
- **The dashboard's Topology button never puts the token in a URL.** For a server on another
  origin the viewer now asks the dashboard tab for the token. Update the connected server as well:
  an older viewer does not ask, and Topology is then opened from that server's own dashboard.
