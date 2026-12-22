---
section: Security
---

- **A topology viewer on another origin no longer receives the dashboard's own token (experimental).**
  `POST /api/topology/credential` (server token or `admin` scope only) mints a read-only token that ends after
  15 minutes, and the dashboard hands that to the viewer in place of its own. A server without the route, or a
  dashboard whose token may not mint (a `read` or `operate` link), gives the viewer nothing, and the viewer asks you to update the server. `/topology/stream` and `/api/tv5/ws`, which took
  only the server token, now also take an issued token that holds `read`; an open socket (and event stream) closes
  when its token is revoked or expires. `nova serve --end-sessions` also revokes these tokens. The server token's behaviour is unchanged.
