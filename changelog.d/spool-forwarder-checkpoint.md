---
section: Fixed
---

- **Two spool forwarders on one directory no longer lose events (experimental).** The slower one could move
  `checkpoint.json` back, and events written after that were never sent. This happened when the nodes of a job
  shared one `NOVAFABRIC_SPOOL_BASE`. `novafabric-spool-forwarder` now locks the spool directory
  (`forwarder.lock`); a second one exits `4`, a new exit code, and sends nothing. Where the filesystem has no
  `flock`, it warns and runs without the lock, and still refuses to move the checkpoint back.
