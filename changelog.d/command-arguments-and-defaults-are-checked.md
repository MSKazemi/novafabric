---
section: Fixed
---

- **Paths a command takes as an argument or chooses itself are checked like `--output`.**
  `nova eval card sign`, which rewrites the card it is given, exits 2 and writes nothing when a
  capsule's seal covers that file. The default output files of `nova incident export` and the
  promotion provenance are checked the same way, and one warning on stderr says when the seal does
  not cover what was written.
