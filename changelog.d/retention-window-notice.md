---
section: Changed
---

- **`nova pii erase` and `nova retention apply` name the retention window and where it comes from
  before they can destroy a key.** One line on stderr, such as `Retention window for destroying a
  key: 0 month(s), from NOVA_AI_ACT_RETENTION_MONTHS.` Upgrade note: v0.122.0 ignored that variable in
  both commands. A value below 6 now shortens the wait, and `0` destroys the key at once.
