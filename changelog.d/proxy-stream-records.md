---
section: Fixed
---

- **The proxies' records agree with what the client saw in five more cases.** With `nova api-proxy`: a gzip stream that
  the upstream closes before its end is recorded, and relayed, as cut short; a stream that delivers an `error` event is
  recorded with `status: error`; parallel tool calls streamed without an `index` are recorded as separate calls; and a
  stream whose lines end in CR alone is recorded with its content. With `nova mcp-proxy`: such a stream is read too, and
  a message nested too deep to parse is recorded as truncated (`io.novafabric.record_truncated`), not as `NoResponse`.
