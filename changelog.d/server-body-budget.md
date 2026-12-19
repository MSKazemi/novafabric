---
section: Changed
---

- **`nova server` now bounds the request-body bytes it holds at once** (experimental). Beyond
  `server.max_inflight_body_bytes` (default 64 MiB), or for capsule uploads
  `server.ingest.max_inflight_upload_bytes` (default 1 GiB), a request is answered `503`
  `server_busy` with `Retry-After`; it was accepted before. Under heavy parallel writing, retry after
  the stated delay or raise the setting; `0` switches it off. With rate limits enabled, a refused
  request still spends a token. See
  [request bodies in hand](docs/operator-guide.md#request-bodies-in-hand-nova-server).
