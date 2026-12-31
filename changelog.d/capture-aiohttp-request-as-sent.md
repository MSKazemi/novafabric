---
section: Fixed
---

- **A call recorded by the `aiohttp` hook now holds the request that was sent.** For a response
  read after the call returned, the record was written from the caller's own JSON body, so messages
  appended or edited while a reply streamed (a chat loop's history) were recorded as sent.
