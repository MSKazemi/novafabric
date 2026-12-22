---
section: Fixed
---

- **`nova server` no longer writes a query-string credential to its access log.** The shared server
  reads credentials from the `Authorization` header only, but its uvicorn access log is on, so a client
  that sent `?token=` or `?access_token=` had the value written with the request line. Both launch
  paths (`nova server start` and `--workers`) now redact every `…token=` and `ticket=` value from
  uvicorn's request lines, as `nova serve` already did.
