---
section: Security
---

- **`nova server start --insecure-no-auth` refuses requests from web pages (works today).** In that
  mode every request is anonymous admin. A cross-origin `Origin` gets 403, and on every
  connection the `Host` must be an IP address, `localhost`, the bind host or a name listed in
  `NOVAFABRIC_SERVER_ALLOWED_HOSTS`. **Behaviour change and upgrade step:** if clients, proxies,
  sidecars or healthchecks reach an insecure-mode server by any other name (a compose or
  Kubernetes service name, a DNS name), add each name to `NOVAFABRIC_SERVER_ALLOWED_HOSTS`
  (comma-separated, without scheme or port) before upgrading. Servers with authentication on
  are unchanged.
