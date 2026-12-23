---
section: Fixed
---

- **An exception whose `__str__` raises no longer changes what `@agent` raises or drops a
  `record.tool` record** (works today). With an OpenTelemetry SDK configured, `@agent` replaced
  the workload's exception with the one from `__str__`; `record.tool` lost the record when payload
  capture was on. The message is now `(unprintable <type>)`.
