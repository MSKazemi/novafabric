---
section: Fixed
---
- Redelivering a webhook delivery whose payload was over 64 KiB sent the stored first part
  of it, which is not valid JSON. It is now refused with `409 not_redeliverable` and nothing
  is sent.
