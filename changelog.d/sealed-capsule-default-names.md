---
section: Fixed
---

- **A default file name chosen in the current directory no longer replaces a sealed file.** Run from
  inside a sealed capsule, `nova evidence completeness`, `evidence bind`, `evidence attest-replay` and
  `consent attest` without `-o` now exit 2 and write nothing when the seal covers the file of that
  name, and warn on stderr when they add a file the seal does not cover. `nova suggest-register`
  without `--output-dir` now refuses to draft into a sealed capsule, as it does for a named directory.
