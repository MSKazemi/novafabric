---
section: Fixed
---

- **A secret-flag value under 4 characters is masked only after its flag in a submit client's error text**, so
  `--token 1` no longer replaces every `1` in the message.
