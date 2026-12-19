---
section: Changed
---

- **Tighter release workflow checks.** The chart is pushed only from a release tag, the image
  check also requires the released version, `scripts/check_build_stamp.py` requires `--sha`,
  and GitHub values reach release scripts through `env:`.
