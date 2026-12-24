---
section: Fixed
---

- **`nova restore` no longer drops legal holds kept beside a linked capsule store (experimental).**
  Holds that older servers wrote beside the link target were not seen after `--force` replaced
  the link. Their active entries are now copied into `<home>/registries/` first. A location that
  cannot be read becomes a hold of its own, which you release once you have checked it.
- **`nova restore` refuses a broken store link before it moves anything (experimental).** It used
  to stop part-way with `FileExistsError`, with the home already moved aside.
