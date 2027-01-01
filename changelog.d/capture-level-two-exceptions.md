---
section: Fixed
---

- **Documentation names the client paths that keep less than the rest.** A direct `urllib3` call records the request
  only (a Bedrock `Converse` reply is recorded), and an `aiohttp` call records its reply only at the `forensic` capture
  level. Their capture is unchanged.
