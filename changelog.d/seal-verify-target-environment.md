---
section: Added
---

- **Maker-checker verification says which environment was signed for** (experimental). A proposal or bypass signed for
  `staging` verified without a word about it, so the result read the same as one for `production`.
  `nova seal verify` now prints `signed for environment: ...`, and both verify routes and
  `verify_sod()` return `target_environment` on a pass. It is shown, not compared with anything.
