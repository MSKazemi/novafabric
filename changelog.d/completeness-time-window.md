---
section: Fixed
---

- **The completeness assertion now reports a time window for model and tool-call records.** It read
  only `started`, `timestamp` and similar keys, so captured capsules showed `time_window: null`. It
  now also reads `started_at` and `finished_at`, and the window runs from the first start to the last
  finish. When the manifest records no capture level, the assertion still says `unknown`, and the
  field description now says that means "not recorded".
