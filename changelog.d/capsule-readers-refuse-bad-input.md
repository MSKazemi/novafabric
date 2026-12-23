---
section: Fixed
---

- **Six more commands no longer report success on a capsule they cannot read.**
  `nova energy attest`, `kg build-provenance`, `kg build`, `kg detect` (target and every
  `--baseline`), `eval contamination-check` and `eval inter-rater` print one `error:` line,
  write nothing and exit 2 when `capsule.yaml` is not a readable manifest, when a directory has
  neither a manifest nor any record they read (`kg detect` and `eval inter-rater` still answer
  "nothing found" there), or (for those that accepted it) when the path does not exist. `eval contamination-check` still exits 4 for a flagged facet.
  Upgrade step: a script that relied on exit 0 for such a directory now gets exit 2.
