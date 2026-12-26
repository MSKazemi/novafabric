---
section: Security
---

- **A secret value with characters that are not ASCII is masked whole** (rule pack `0.15.5`,
  experimental). A password under a quoted JSON key, or a value after a name such as `password=`,
  stayed readable, wholly or in part, when a character of it was stored as `\uXXXX` or `\/`,
  and after a name also when it was not ASCII as it stands. So did a secret in a URL and a
  `Bearer` token in text that writes `/` as `\/`. Capsules written before are not changed.
