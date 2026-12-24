---
section: Security
---

- **A redirect hop is recorded without its query and fragment** (works today). The server chooses
  a redirect target, and HTTP capture kept its whole query, except a value that a secret rule
  matched. Hops listed by the `httpx`, `aiohttp`, `requests` and `urllib3` hooks, and the calls
  `requests` and `urllib3` make to follow a redirect, now keep scheme, host, port and path only. With
  `requests` this holds each time such a request is sent, for example `response.next` sent again
  after a timeout, or a `copy()` of it. The URL the program asked for is recorded as before.
  Capsules already written are unchanged: check their
  `network_events.jsonl` before sharing them.
