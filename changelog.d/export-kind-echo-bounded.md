---
section: Changed
---

- **A 400 from the export-kind routes (`POST /api/compliance/export/{kind}`) now quotes only the
  start of a long submitted value**, lists at most ten unknown keys, escapes unprintable characters
  and is at most 1000 characters. It still names the field and the allowed values.
