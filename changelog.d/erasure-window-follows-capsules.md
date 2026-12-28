---
section: Fixed
---

- **The retention window of `nova pii erase` now runs from the newest capsule that uses the
  subject's key, not from the day the key was made** (experimental). A key made long ago was
  destroyed although capsules captured with it were only days or seconds old, by the command, both
  erasure routes of `nova serve` and the console. `dek.db` now records when each key was last given
  to a capture, so a capsule stored in another directory or still being captured counts too, and the
  capsules are looked at again right before the key is destroyed. Where the age cannot be
  established (a capsule that cannot be read, has no date or is not in the store; a date in the
  future), the erasure is deferred and the receipt's `reason` says why.
  `nova retention plan` and `apply --dry-run` now show a crypto-shred inside the window as
  `deferred`, as `apply` records it, and `retention status` counts it as one apply would not do.
  Capsules are found at any depth of a store, and the files below a capsule folder count as that
  capsule's data. The stores are walked before the write lock of `dek.db` is taken, so captures do
  not wait for a large one, and the legal holds are read after that walk, so one placed during it
  keeps the key. `GET /api/compliance/erasure/status` shortens the server paths in a
  receipt for a credential below `admin`. `nova pii dek-rows remove` uses the same window, and
  the console shows why an erasure was deferred.
  **Upgrade:** a key made by an earlier release has no record of its use. Its erasure is deferred
  when no capsule of the subject can be found, or without `NOVA_PII_PEPPER`; capsules of such a key
  that were written outside the searched stores are not seen. A link that leads out of a store is
  not followed and defers such a key: pass its target as `--capsule-dir`. Pass
  `--retention-months 0` when no window applies.
