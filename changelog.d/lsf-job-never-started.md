---
section: Fixed
---
- **An `lsf` job that LSF never started is no longer recorded as completed.** When `bjobs`
  gives `TERM_CWD_NOTEXIST` (for example with `LSB_EXIT_IF_CWD_NOTEXIST=Y`) or
  `TERM_PRE_EXEC_FAIL` for a failed job, the run is `failed_setup` with exit code 127 and
  says that the command was not run. It was `completed` with the job's exit code. Not
  verified against a live LSF cluster.
