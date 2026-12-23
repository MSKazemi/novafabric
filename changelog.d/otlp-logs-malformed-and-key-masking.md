---
section: Fixed
---

- **`POST /api/otlp/v1/logs` refuses a malformed entry instead of dropping it.** A `resourceLogs`
  or `scopeLogs` entry, or a log record, that is not an object was skipped and the response reported
  nothing rejected. The request is now a 400, as on the traces route.
- **The OTLP log store masks attribute keys.** Secret-scanner rules now apply to keys as well as
  values, and a `severityNumber` that is a string other than an enum name is no longer stored.
