---
section: Fixed
---

- **A path you type is never looked up as a run id, in any command.** When `./<id>` or `<id>/` did
  not exist, these commands used the capsule of that name in your store instead, and could exit 0:
  `nova evidence attest-replay` (signed it), `evidence bind`, `evidence bind-custody`,
  `evidence check-admissibility`, `evidence completeness`, `export-blob`, `export-examiner pccp`,
  `ingest-capsule`, `suggest-register`, `session add`, `classify from-capsule`, `pii status`,
  `diff` and `diagnose`. It is now an error; a plain run id works as before.
  `nova ingest-capsule ./<path>` is now relative to the working directory, not to the capsule
  directory. `nova diagnose` and `export-examiner pccp` take run ids only.
- **More JSON reports name the capsule that was read**, as `capsule_path`: `nova diagnose`,
  `nova consent record|withdraw|show|verify` and `nova insurance liability show`, `sla verify`,
  `coverage check` and `insurability`.
