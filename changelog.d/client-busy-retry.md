---
section: Changed
---

- **The Python client retries a `POST` the server turned away before running it** (experimental).
  A `503` with the header `X-Nova-Admission: busy`, which `nova server` sets when it had no room and
  no handler saw the request, is sent again after the `Retry-After` time, at most 3 times, then raised
  as `ServerBusyError` (a `ServerError`). Every other `POST` failure is raised at once, as before, and
  `GET` retries are unchanged. `RetryConfig(max_attempts=1)` switches retrying off.
