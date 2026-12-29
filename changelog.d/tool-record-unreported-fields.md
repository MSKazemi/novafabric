---
section: Changed
---

- **A tool-call record may leave out what its source did not report** (experimental).
  `tool-call.schema.json` no longer requires `transport`, `mutates`, `arguments`, `result`,
  `started_at`, `finished_at` or `duration_ms`, so imported tool records validate. Absent means
  unknown. Every record that validated before still does. Readers treat absence as unknown: a
  mocked replay does not serve a record without the call's arguments, or without the result of a
  successful call; schema validation of an absent value is `null`; and the console says
  `mutation not recorded`. A tool that reads records must not take a missing `mutates` for `false`.
