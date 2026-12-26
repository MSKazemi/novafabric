---
section: Fixed
---

- **A capsule whose manifest holds a password or token that only its key names can be sealed.** Such
  a value, for example a password with a space or a quote in it, was left as it was, and the last
  check before sealing then refused the manifest. The whole value is now masked.
