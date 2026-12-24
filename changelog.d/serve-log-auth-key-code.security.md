---
section: Security
---

- **The logs of `nova serve` and `nova server` mask `auth`, `key` and `code` URL parameters** (works today). The value of
  `?auth=…`, of `?key=…` from 8 characters and of `?code=…` from 16 was written as sent, also when the name was
  written `key[]=` or with percent-encoded letters, and in a percent-encoded URL (`?next=%2Fcb%3Fkey%3D…`). The
  limits are those of the capsule scanner; `filter[key]=` and a `key=…` outside a URL stay readable. Check logs
  written by an earlier release before you pass them on.
