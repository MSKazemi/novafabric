---
section: Changed
---

- **The key lists in the response of `POST /api/otlp/v1/traces` are searched for secrets and bounded
  (experimental).** `unmapped_attribute_keys` and `content_fields_withheld` hold names the sender chose;
  each is now cut like other names and lists at most 32 entries, the last of which says how many more.
