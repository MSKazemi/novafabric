---
section: Security
---

- **`nova mcp-proxy --listen` refuses requests from web pages (works today).** It forwarded any
  POST, adding the credentials of `--upstream-url`, so a cross-site or DNS-rebinding page in the
  user's browser could call the upstream MCP server's tools. A foreign `Host` or `Origin` now
  gets 403. **Behaviour change:** a client that reaches the proxy by a name other than a loopback
  name or the `--listen` host (a container or service name) needs the new `--allowed-host NAME`.
