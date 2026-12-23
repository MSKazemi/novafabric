---
section: Added
---

- **TypeScript SDK (experimental): deadlines, abort and `Retry-After`.** `timeoutMs` (client or call) and an
  `AbortSignal` bound a call, and every API error carries `retryAfter` when the server sent `Retry-After`,
  as `503 stream_busy` does. The `ServerBusyError` constructor no longer takes a third argument,
  `retryAfter`: read it from the refusal passed as the first. `api/openapi.yaml` now declares the `findings` list that
  `GET /v0/capsules/{run_id}` sends with `seal_invalid`.
