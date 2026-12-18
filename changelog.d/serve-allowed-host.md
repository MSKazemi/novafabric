---
section: Added
---

- `nova serve`: `--allowed-host` (repeatable) and `NOVAFABRIC_SERVE_ALLOWED_HOSTS` list host names or IP
  addresses the dashboard answers under besides the loopback names (**experimental**). Exact match, any port,
  no wildcards; none by default. It applies to HTTP routes, static files, event streams and WebSockets;
  `X-Forwarded-Host` is not read. The Compose files pass the variable through. A request with more than one
  `Host` header is now refused.
