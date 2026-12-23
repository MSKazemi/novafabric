---
section: Fixed
---

- **A retried or redirected HTTP call is recorded once, with its final status** (works today). With
  capture on, a `urllib3` request that got a 503 and was retried was recorded as two successful model
  calls, with no 503; a redirect followed by `urllib3` or `requests` was recorded once per hop with the
  final status. Both now write one record and one network event for the call the program made, as for
  `httpx` and `aiohttp`; the attempts in between are not listed. `urllib3.PoolManager` follows
  redirects itself, one request per hop, and each hop is still recorded with its own status.
