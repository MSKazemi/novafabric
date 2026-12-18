---
section: Added
---

- **Release builds now record the commit they were built from, so a release candidate and the
  release cut from it can be told apart.** The wheel, the container image and the Helm chart carry
  the commit; `nova --version` prints `novafabric X.Y.Z (build <commit>)`, and `/api/version` and
  `/v0/version` report it as `build_sha` (`git_sha`), with a new additive field `build_sha_source`:
  `stamp` for a release build (or `NOVA_BUILD_SHA`), `git` for a source checkout, `unknown` otherwise.
  The release workflows fail when an artifact reports `unknown` or anything but a stamp. An installed
  wheel or image made without a commit still works and says `unknown`; a source checkout shows its
  git commit labelled `(git <commit>, not a release build)` and is never presented as a build.
  `nova --version` stays one line, with the build appended: a script that compares the whole line
  with `novafabric X.Y.Z` now sees the suffix, while one that reads the second word is unaffected.
  The airgap bundle is not stamped yet.
