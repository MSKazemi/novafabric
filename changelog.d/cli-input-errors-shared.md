---
section: Fixed
---

- **A missing, damaged or wrong-type input ends with one `error:` line.** Commands that printed a
  traceback for a file that is not UTF-8, not YAML, not there, or a directory where a file was
  expected now exit 2. `nova eval card sign|register`, `nova kg init|ingest`,
  `nova lineage-store migrate` and `nova export-compliance genai-profile` report the same way for
  their own input errors, and `nova kg build` creates the parent directory of its store.
- **A named path that does not exist is no longer a success.** `nova migrate-schema`,
  `nova retention plan|apply|status`, `nova run lineage --spool-dir`, `nova eval score list`,
  `nova export-model-independence --capsule-id … --data-dir` and `nova kg build` exit 2.
  `nova kg status|query|audit` exit 1 for a `--path` (or `NOVA_KG_PATH`) with no graph;
  `nova kg audit` with no default graph yet says there is nothing to audit and exits 0.
