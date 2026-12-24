---
section: Changed
---

- **`nova pricing add --image` says on stderr that the price is not used** (works today). The price is stored per
  image, but capsules record image tokens, so no call is priced with it. The note names the unit to
  set instead. The exit code and stdout are unchanged.
