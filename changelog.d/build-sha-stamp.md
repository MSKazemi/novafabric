---
section: Added
---

- **Release builds now record the commit they were built from, so a release candidate and the
  release cut from it can be told apart.** The wheel, the container image and the Helm chart carry
  the commit; `nova --version` prints `novafabric X.Y.Z (build <commit>)`, and `/api/version`
  reports it as `build_sha`. The release workflows fail when an artifact reports `unknown`. A
  build made without a commit, such as a source checkout without git or a plain `docker build`,
  still works and reports `unknown`. `nova --version` stays one line, with the build appended:
  a script that compares the whole line with `novafabric X.Y.Z` now sees the suffix, while one
  that reads the second word is unaffected. The airgap bundle is not stamped yet.
