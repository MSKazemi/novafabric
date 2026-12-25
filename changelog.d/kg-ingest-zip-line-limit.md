---
section: Security
---

- **`nova kg ingest` no longer holds a very long line of a capsule ZIP in memory (experimental).** A line over 16 MiB
  in an event file is left out, with a warning that names the archive, the file and the line.
