---
section: Security
---

- **`nova server` gives one caller at most three quarters of each request-body total**
  *(experimental)*. The requests of one token subject or API-key owner that are in hand together are
  bounded by that share of `max_inflight_body_bytes` and of `ingest.max_inflight_upload_bytes`; past
  it the answer is **503** `server_busy`, as for a full total. A caller's only request is served, and
  the local token has no share.
