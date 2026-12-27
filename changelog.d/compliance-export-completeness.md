---
section: Fixed
---

- **`nova export-rocrate` packs every file of the capsule.** It held the top-level files and the
  seal only, while its description said it held the run's files, so `inputs/` and `outputs/` were
  missing without a word. What is left out now (files added after sealing, special files, names no
  archive can hold) is printed and named in the crate metadata. File `@id` values are
  percent-encoded as RO-Crate 1.1 asks. `export-rocrate-science` carries the same files.
  Crates get larger, and on a `nova serve` with `--max-diff-bytes` (a shared server has a default)
  the RO-Crate route now counts every file against that limit. Below `admin` the route gives the
  same files as the audit bundle route: all but the hidden ones.
- **`nova export-examiner bagit` writes an RFC 8493 manifest.** Payload paths lacked the `data/`
  prefix, so a BagIt validator rejected the bag. `%`, CR and LF in names are now percent-encoded,
  `Bag-Size` has a unit, `Payload-Oxum` is written, and the tag manifest covers `verify.sh`.
  A capsule id that is not one plain name is refused. Make bags again if you need them to validate.
- **The `verify.sh` in a bag fails when the bag does not match.** It passed with an empty manifest,
  and never looked for files the manifest does not list. It now fails on an empty or missing
  manifest, a changed, missing or unlisted file, and a symbolic link. It checks that the bag agrees
  with its own manifests, not who made it: the bag is not signed.
- **A failed RO-Crate or BagIt export no longer removes or truncates the archive already at the path.**
  Both are written beside it and replace it only when complete. A new archive is created with mode
  `0600`, as Evidence Bundles are.
