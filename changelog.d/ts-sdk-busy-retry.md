---
section: Changed
---

- **The TypeScript SDK retries a request the server turned away before running it** (experimental).
  A `503` with the header `X-Nova-Admission: busy` is sent again after the `Retry-After` time, at most
  3 times, then thrown as `ServerBusyError` (a `NovaFabricApiError`), as the Python client does.
  Nothing else is retried. `busyMaxAttempts: 1` switches it off. See
  [retries](packages/nova-sdk-ts/README.md#retries).
