---
section: Changed
---

- **A release now publishes only when every mandatory check passed on the tagged commit
  (experimental).** Besides CI, the gate requires Collector CI, the pip and npm audits, the license
  policy and the metadata-store gate, each from a run on `main` started before the tag and at most
  24 hours old; a missing, stale or unreadable result blocks. Maintainers push the release commit
  first, run the path-filtered checks on `main`, confirm with
  `scripts/require_green_ci.py --pre-tag vX.Y.Z --sha <commit>`, then push the tag
  ([release process](docs/release-process.md), step 7). `Collector CI` can now be run by hand.
