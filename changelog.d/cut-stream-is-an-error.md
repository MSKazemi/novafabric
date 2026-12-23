---
section: Fixed
---

- **A raw HTTP stream that breaks part-way is recorded as a failed call.** Calls made through
  `httpx`, `httpx2`, `requests`, `urllib3` or `aiohttp` outside an SDK said `success` with no
  error when the connection dropped during the body. The record now says `status: "error"` with
  an `error` block and `io.novafabric.stream_failed`, also when the body itself is not stored.
  A caller that stops reading early is still a success. A call whose body is still unread is now
  recorded when that read ends rather than when the headers arrive; one still unread when
  capture ends, or dropped without being closed, is recorded as `partial` with the reason,
  and is not served on replay. A `urllib3` stream cut under
  `requests` or `botocore` is no longer mistaken for one the caller closed. Existing capsules
  are unchanged.
