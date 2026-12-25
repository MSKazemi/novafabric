---
section: Fixed
---

- **A redirected `urllib3.PoolManager` model call is recorded once, with its final status** (works
  today). Each hop to a known model host was a model call of its own, so one call counted as two or
  more and the hop that answered 307 read as a successful call. The record now keeps the URL the
  program asked for and the status of the last answer, or an error when the redirect target cannot be
  reached or there are too many redirects. A hop to another scheme, host or port still adds a network
  event. Call counts of capsules recorded earlier do not change.
