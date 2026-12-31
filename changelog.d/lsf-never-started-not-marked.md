---
section: Fixed
---

- `nova capture --runner lsf` no longer marks a job LSF says it never started (`TERM_CWD_NOTEXIST`,
  `TERM_PRE_EXEC_FAIL`) for a missing error log. Experimental; checked with stand-in `bsub` and
  `bjobs` commands, not on an LSF cluster.
