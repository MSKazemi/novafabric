---
section: Added
---

- **`scripts/measure_slo_catalog.py` measures every `measured` entry of the SLO catalog again on one
  named machine** (experimental). It also measures `nova seal log verify` on a log of 1,000,000 entries
  and the comparison of two runs of 100,000 model and 100,000 tool calls. Each step runs several times;
  the raw results are saved with the machine, the versions and the commit. A missing tool, a busy
  machine or a failed step ends it with an error, never with a partial pass. `--judge` says which
  values may be published, by rules written before the first results. For maintainers; it is not
  part of the installed package.
