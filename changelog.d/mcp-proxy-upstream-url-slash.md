---
section: Fixed
---

- **`nova mcp-proxy` HTTP mode requests `--upstream-url` exactly as given.** A trailing `/` was
  removed, so a server that redirects `/mcp` to `/mcp/` sent the client past the proxy, and the call
  was recorded as `NoResponse`. If your server answers only without
  the trailing `/`, drop it from `--upstream-url`.
