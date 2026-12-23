---
section: Fixed
---

- LangGraph adapter (experimental): runs started through `with_config`, `with_retry`, `with_fallbacks`,
  `with_types`, `with_listeners`, `with_alisteners`, `bind` or `copy`, and `astream_log`, `transform`
  and `atransform`, wrote no capsule. Each call now writes one, with its final outcome.
