---
section: Fixed
---

- **`nova embodied sim2real verify` no longer says OK when it compared nothing.** For a
  capsule without a `run_id`, with no matching checkpoint and no local file given, it now
  reports `ok: false` with a `nothing_compared` finding, prints `NOT CHECKED` and exits `2`
  instead of `0`. The console read answers the same verdict. To verify such a capsule, pass
  `--policy`, `--env` or `--randomization` with the local file.
