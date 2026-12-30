---
section: Fixed
---

- **Server: two uploads of one capsule at the same time no longer answer 500** (experimental).
  A client that sent an upload again while the first was still being stored could get a server
  error. It is now told that the capsule already exists (409), and the stored capsule is left as
  it was.
