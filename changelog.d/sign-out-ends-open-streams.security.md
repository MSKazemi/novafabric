---
section: Security
---

- **Signing out of the dashboard also ends what the session left open** (experimental). **Disconnect** closes the
  event streams and WebSockets that session opened, at once, and revokes the 15-minute `topology-viewer` tokens it
  asked for. `nova serve --end-sessions` closes the open streams of every session within 15 seconds; it already
  revoked those tokens. Before, both ended only the next request, and a stream opened on the server token went on
  until its page was closed. Signing in again from a page that is still signed in, or was until a time limit,
  continues that sign-in, or ends it when the token is another one. A session that times out, and a stream that a
  script opened with a token, are not affected.
