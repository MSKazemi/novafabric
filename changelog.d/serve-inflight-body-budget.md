---
section: Added
---

- **`nova serve` bounds the request-body bytes it holds at once (experimental).**
  `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` counts the bodies of all requests together, the OTLP routes
  included. A request that would take the total past it is answered 503 with `Retry-After: 5`, with
  `X-Nova-Admission: busy` when no handler had seen it. It is on by default (64 MiB) on a shared server
  (non-loopback bind, OIDC, or a listed host) and off on a server only this machine reaches; `0`
  switches it off. A shared server that holds more than four 16 MiB bodies at once now refuses the
  later ones until earlier ones end; set the variable to `0` to keep the earlier behaviour. The
  operator guide states the default, the nginx limits to set at a reverse proxy, and what is not
  bounded: responses built and not yet sent. The bound is the design; its memory under load is not yet
  measured on a VM. The measuring script is `scripts/bench_serve_bodies.py`.
