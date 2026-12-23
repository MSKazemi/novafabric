---
section: Security
---

- **`nova server --insecure-no-auth` refuses requests from web pages (works today).** In that
  mode every request is anonymous admin, so a cross-site page could upload capsules and a
  DNS-rebinding page could use the whole API. A cross-origin `Origin` now gets 403, as does a
  foreign `Host` on a connection that arrives on a loopback address. **Behaviour change:** a
  local reverse proxy or sidecar that keeps another name in `Host` needs
  `NOVAFABRIC_SERVER_ALLOWED_HOSTS`. Servers with authentication on are unchanged.
