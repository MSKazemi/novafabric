---
section: Added
---

- **Run:ai import: fixture manifest and edge-case tests (experimental).** The synthetic fixtures
  now name the upstream schema revision and licence they were compared with, and tests cover
  recreated workloads, record order and clock differences.
- **A partial Run:ai workload list is no longer reported as complete.** A workload file with a
  `next` page marker gives `UNKNOWN` (`workload_partial_export`) at import and at verify,
  including for a statement signed before this check.
