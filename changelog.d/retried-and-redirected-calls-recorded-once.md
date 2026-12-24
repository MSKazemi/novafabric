---
section: Fixed
---

- **A retried or redirected HTTP call is recorded once, with its final status** (works today). A
  `urllib3` request that got a 503 and was retried was recorded as two successful model calls, and a
  redirect followed by `urllib3` or `requests` once per hop. A redirect to another scheme, host or
  port still adds a network event for that hop. `urllib3.PoolManager` follows redirects itself, so
  each of its hops to a known model host is recorded.
