---
section: Fixed
---

- **A Google ADK run that ends on an error event is no longer recorded as `success`** (works today).
  When a model answer is refused or cut short (for example `error_code: SAFETY`), ADK does not
  raise. The capsule is now `failure` with `error.type: AdkEventError`; the provider's error text is
  kept only at a payload capture level. An error that the same agent follows with an answer stays
  `success`.
