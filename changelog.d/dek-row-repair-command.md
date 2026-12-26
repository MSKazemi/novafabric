---
section: Added
---

- **A key row that cannot be read can be repaired or removed without SQL (experimental).**
  `nova pii dek-rows list` names the damaged rows of `dek.db` without printing key material;
  `repair` fills a damaged column from a stated subject or another copy of the store; `remove` deletes
  one row. Nothing changes without `--confirm`. A removal is refused under a legal hold, a WORM lock or
  the retention window, and needs an extra flag when no erasure of the key is on record, and a second
  one when the row then shows no subject either. The row is copied to `dek-row-backups/` first (that file holds the key: delete it
  when you are done), and each change writes a `dek_row.repair` or `dek_row.remove` audit entry.
