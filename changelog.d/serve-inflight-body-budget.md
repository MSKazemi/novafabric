---
section: Changed
---

- **A shared `nova serve` now turns away request bodies beyond 64 MiB held at once.** Upgrading: a
  server that binds beyond loopback, has OIDC configured or lists a host (`--allowed-host`) answers
  503 with `Retry-After: 5` to a request that would take the bytes of all request bodies in hand past
  64 MiB, which with the default 16 MiB per-request cap is the fifth body at once. Set
  `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES=0` to keep the earlier behaviour, or a larger number of bytes to
  allow more. A server only this machine reaches is unchanged (off unless the variable is set). The
  variable's exact semantics are **experimental**: it counts bytes as they are read, the OTLP routes
  included, and a refusal before a body is read carries `X-Nova-Admission: busy`. The operator guide
  states the default, the nginx limits to set at a reverse proxy, and what is not bounded: responses
  built and not yet sent. The bound is the design; its memory under load is not yet measured on a VM.
  The measuring script is `scripts/bench_serve_bodies.py`.
