---
section: Security
---

- **The WebSockets of `nova serve` check `Origin`.** `/topology/stream` and `/api/tv5/ws` refuse a
  browser page whose `Origin` does not match the `Host` asked (close code 4403). Clients that send
  no `Origin` are not affected. A reverse proxy must pass the public `Host` on.
- **Open streams are limited per token.** At most 32 event streams and WebSockets together (429,
  WebSocket close 4429); `NOVA_SERVE_MAX_STREAMS_PER_CREDENTIAL` changes the number.
