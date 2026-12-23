---
section: Fixed
---

- LangGraph adapter (experimental): runs started through `with_config`, `with_retry`, `with_fallbacks`,
  `with_types`, `with_listeners`, `with_alisteners`, `bind` or `copy`, and `astream_log`, `transform`,
  `atransform` and the v3 `stream_events` run object, wrote no capsule. Each call now writes one.
- The LangGraph wrapper of a compiled graph is now a LangChain `Runnable`, so it can be piped, mapped,
  used as a tool or added as a node, and those runs are captured.
- A LangGraph run paused by `interrupt()` or a breakpoint was recorded as `success`; it is now
  `partial` with `metadata.partial_reason: interrupted`.
- The throughput and executive-summary reports counted a `partial` run that exited 0 as a success.
