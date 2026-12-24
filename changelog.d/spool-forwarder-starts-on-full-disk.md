---
section: Fixed
---

- **The spool forwarder starts on a disk with no free inodes (experimental).** It could not create `forwarder.lock`
  and exited `1`, so it never sent and deleted the events that filled the disk. It now also locks the spool
  directory, which needs no space, and at start it deletes the acknowledged segments an earlier forwarder left.
- **The Slurm epilog names events left uncommitted by a killed writer (experimental).** A forwarder up to v0.122.0
  exits `0` with a `*.jsonl.staged` or `*.jsonl.tmp` file in the spool; the epilog's log now says that the file is there.
