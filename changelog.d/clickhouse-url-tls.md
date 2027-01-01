---
section: Security
---

- **An `https://` `NOVA_CLICKHOUSE_URL` now connects with TLS** *(experimental)*. It also takes
  port 8443 when the URL names none, as does `clickhouses://`. A server that speaks plain HTTP
  needs an `http://` URL.
