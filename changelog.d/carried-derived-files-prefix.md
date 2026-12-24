---
section: Fixed
---

- **The bundle's verification recipe no longer says files outside the seal are never in the bundle.**
  With `nova export-evidence --include-derived` they can be, and the recipe in `README.md` now says
  where. Carrying applies to single-capsule CLI export only; `nova verify` in 0.107.0 and 0.114.0
  passes a carrying bundle without any note.
- **A carried file must be claimed under its own run.** Bundle verification now fails a signed claim
  that is not `derived/<path>`, or `derived/<run_id>/<path>` for a run in a capsule set. It accepted
  any path under `derived/`.
