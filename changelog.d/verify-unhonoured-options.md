---
section: Changed
---

- **`nova verify` exits 2 for an option the run would not read, on every verify path.** A capsule
  directory with the local backend refuses `--public-key`, `--dest`, `--capsule-id` and `--home`.
  An export manifest and `--backend sigstore` refuse the options of the other paths, such as
  `--ca-bundle` or `--crl-strict`. `--check-redaction` reads only `--ca-bundle` and, with it,
  `--crl-dir` and `--crl-strict`. These were dropped silently before; remove them from scripts.
