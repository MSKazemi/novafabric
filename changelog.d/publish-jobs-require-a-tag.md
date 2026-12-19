---
section: Changed
---

- **The PyPI and Helm chart publishing jobs require a release tag themselves.** A manual run from
  a branch already failed the release gate; these jobs are now also skipped on any ref that is not
  a `v*` tag.
- **The release gate and `--pre-tag` name each mandatory check they cannot require yet**, as
  `not implemented: skipped`. What passes or fails is unchanged.
