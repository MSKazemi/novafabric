---
section: Fixed
---
- `nova export-blob --dest file:///path` writes to that absolute path instead of
  a relative directory named `file:`. A `file:` URI naming another host or a
  relative path is refused.
  Blobs that earlier `file:///` exports wrote are not moved: they are under `./file:/`
  in the directory the command ran from, and verifying such a manifest elsewhere
  needs `--dest`.
