---
section: Security
---

- **`nova api-proxy` and `nova mcp-proxy --listen` refuse requests from web pages (works
  today).** They forwarded any request, adding the credentials of `--upstream-url`, so a cross-site or DNS-rebinding page in the
  user's browser could call the upstream LLM API or MCP server. A foreign `Host` or `Origin` now
  gets 403, as does a request with no `Host`, or with a `Sec-Fetch-Site` other than
  `same-origin` or `none` (a cross-site `GET` sends no `Origin`). **Behaviour change:** a client that reaches the proxy by a name other than a loopback
  name or the `--listen` host (a container or service name) needs the new `--allowed-host NAME`.
