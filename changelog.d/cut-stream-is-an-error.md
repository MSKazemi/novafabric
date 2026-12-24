---
section: Fixed
---

- **A raw HTTP stream that breaks part-way is recorded as a failed call.** Calls made through
  `httpx`, `httpx2`, `requests`, `urllib3` or `aiohttp` outside an SDK said `success` when the
  connection dropped during the body; the record now says `status: "error"`. A caller that stops
  reading early is still a success. A body still unread when capture ends is recorded as `partial`
  and is not served on replay. Existing capsules are unchanged.
