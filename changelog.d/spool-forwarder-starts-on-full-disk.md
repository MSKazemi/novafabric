---
section: Fixed
---

- **The Slurm epilog names events left uncommitted by a killed writer (experimental).** A forwarder
  up to v0.122.0 exits `0` with a `*.jsonl.staged` or `*.jsonl.tmp` file in the spool; the epilog's
  log now says that the file is there.
