---
section: Fixed
---

- **`nova experiment run` refuses an experiments directory inside a sealed capsule before it runs anything.** With
  `NOVAFABRIC_EXPERIMENTS_DIR` (or the default `./.novafabric/experiments` under a sealed capsule as the working
  directory) pointing into a sealed capsule, the command ran the target once per dataset item and only then refused
  to store the result. It now refuses first, exit 2, with the target never started. `--experiments-dir` was already
  refused up front by the output-option guard.
