---
section: Fixed
---
- `nova capture --runner lsf` marks the capsule when the job's error log is not there after
  the job: the job script now creates the `-e` file on the execution host, so a missing one
  means stderr was lost, not that the job wrote none. Experimental; checked with stand-in
  `bsub` and `bjobs` commands, not on an LSF cluster.
