---
section: Fixed
---

- **`nova server start` no longer refuses the variables Kubernetes sets for a Service** (works
  today). With a Service called `nova-tls` in the namespace, `NOVA_TLS_PORT=tcp://10.0.0.1:443` was
  read as a misspelt TLS setting. With one called `novafabric-server`,
  `NOVAFABRIC_SERVER_PORT=tcp://…` was read as the port and stopped the server; the port now comes
  from the server's file, or is the default.
