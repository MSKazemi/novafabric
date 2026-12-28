---
section: Fixed
---

- **An export no longer writes through a link at its default file name.** `nova lineage export-prov`,
  `export-system-card`, `export-hipaa-proof`, `export --html`, `export-rocrate`, and
  `export-examiner bagit` at the bag's name in `--output-dir`, now remove a link or hard link found
  there and write a new file, leaving what it pointed to as it was. `export-aibom` and
  `aibom generate` still refuse a symbolic link, and now replace a hard link at `aibom.json`. A path
  you give with `--output` is followed as before.
- **A failure while an export is being built keeps the earlier output file.** The file is opened only
  for complete output and is written in place, so it keeps its owner, group, permissions, ACL and
  hard links. A failure during that last write, such as a full disk, can still leave it partial.
- **PROV-N export no longer fails on text that is not UTF-8.** A run whose command held such an
  argument exited `2` and left the `--output` file empty. The bytes are now spelled as `\udXXX` text,
  as PROV-JSON spells them.
