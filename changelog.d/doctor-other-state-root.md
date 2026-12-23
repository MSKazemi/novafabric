---
section: Changed
---

- **`nova doctor` now names seal bundles, not only proposals, kept in an older state location.** With
  `NOVAFABRIC_HOME` unset, it lists by id the capsules with a proposal, approval or bypass that is under
  an older directory and not under the one `nova seal` writes, and names `nova seal migrate-bundles`,
  which copies them (0.121.0 listed proposals only and gave a `mv` command). It still only lists them: it
  reads no bundle, moves no file and creates no directory.
