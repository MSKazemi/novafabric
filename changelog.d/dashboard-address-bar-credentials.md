---
section: Security
---

- **The dashboard removes every form of a token from its address bar.** It removed `?token=` and
  `?ticket=` when it started, but left `?access_token=`, a name in capitals (`?TOKEN=`) and a token
  written into the fragment (`#token=`) in the address and the browser history. None of these signs
  in; the page now removes them too and says that such a link is no longer accepted.
