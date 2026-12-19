---
section: Changed
---

- **The PyPI and Helm chart publishing jobs require a release tag themselves.** A manual run from
  a branch already failed the release gate; these jobs are now also skipped on any ref that is not
  a `v*` tag.
