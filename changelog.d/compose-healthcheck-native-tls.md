---
section: Fixed
---

- **The Compose healthcheck works with native TLS.** With `NOVA_TLS_CERT_PATH` and
  `NOVA_TLS_KEY_PATH` set (in server mode also `NOVA_TLS_ENABLED`), the stack served HTTPS while
  the probe asked over HTTP, so `nova` never became healthy. A probe that fails over HTTP is now
  tried over HTTPS, which covers TLS set only in `server.yaml`. The preflight's advice now says to
  mount both files too.
