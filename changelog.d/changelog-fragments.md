---
section: Changed
---

- **A change no longer edits `CHANGELOG.md`; it adds a fragment under `changelog.d/`.** Every pull
  request used to edit the same lines of `## [Unreleased]`, so one merge made the open ones conflict.
  `scripts/fold-changelog.py` folds the fragments into `[Unreleased]` when a release is prepared (and,
  with `--version` and `--date`, cuts the release heading), and `--check` validates them without
  writing. This affects contributors and maintainers only, not users of `nova`. Format:
  [`changelog.d/README.md`](changelog.d/README.md).
