---
section: Fixed
---

- **`nova restore` no longer drops legal holds kept beside a linked capsule store (experimental).**
  Holds that older servers wrote beside the link target were not seen after `--force` replaced
  the link. Their active entries are now copied into `<home>/registries/` first. A location that
  cannot be read becomes a hold of its own, which you release once you have checked it.
- **`nova restore` refuses a broken store link before it moves anything (experimental).** It used
  to stop part-way with `FileExistsError`, with the home already moved aside.
- **`nova restore` no longer brings back a capsule that a retention purge erased after the set was
  taken (experimental).** The capsule, its stored scores and its index rows are left out, and the
  restore names it. `nova capsule delete` and API deletes are ordinary deletes and are still
  undone by a restore.
