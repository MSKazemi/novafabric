---
section: Security
---

- **A credential in a percent-encoded URL is masked in capsules** (works today; rule pack 0.15.0). When a URL was itself
  a value, such as a redirect target, its credential parameters (`?next=%2Fcb%26token%3D…`) and its password
  (`postgresql%3A%2F%2Fuser%3A…%40host`) were kept. They are now masked under the same names and lengths as in a plain
  URL, also when the URL was encoded up to three times, or only in part (`?token[]%3D…`, `https://user:…%40host`).
  Capsules already written are unchanged: check any that recorded
  such a URL, and change the credential.
