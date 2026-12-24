---
section: Fixed
---

- **A retried or redirected HTTP call is recorded once, with its final status** (works today). With
  capture on, a `urllib3` request that got a 503 and was retried was recorded as two successful model
  calls, with no 503; a redirect followed by `urllib3` or `requests` was recorded once per hop with the
  final status. Both now write one call record and one network event for the URL the program asked for,
  as for `httpx` and `aiohttp`. A redirect to another scheme, host or port adds a network event per
  such hop, with its own status, so the capsule still lists that host, and strict replay refuses an
  unserved `POST` to it. Retries, and hops on the asked scheme, host and port, are not listed.
  `httpx` and `aiohttp` redirect targets are not listed. `urllib3.PoolManager` follows redirects
  itself, one request per hop; each hop to a URL-registry model host is recorded with its own status.
