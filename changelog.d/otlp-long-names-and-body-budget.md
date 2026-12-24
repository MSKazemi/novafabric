---
section: Security
---

- **One OTLP trace request with a very long name no longer stops `nova serve` for seconds**
  (experimental). The instrumentation scope's name was searched for secrets whole, on the event loop,
  and so were span, tool, agent, guardrail and target names. A name over 4,096 characters is now
  replaced by `[withheld: N characters]` without being searched, and a trace request is decoded and
  mapped in a worker thread. The logs route applies the same limit to attribute keys, severity text,
  service names and event names.
- **The names of one OTLP request are searched for secrets up to 131,072 characters in total**
  (experimental). A name counts once. Further names are withheld in the same way, and
  `names_withheld` in the answer (for traces also `metadata.otlp.names_withheld`) says how many.
- **An OTLP request that is cancelled stays in the body budget until its write has ended.** Its bytes
  were given back while the write went on, so `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` did not limit such
  writes. The operator guide now says what bounds the OTLP routes.
