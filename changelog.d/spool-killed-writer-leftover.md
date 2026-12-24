---
section: Fixed
---

- **An event left by a killed writer is no longer lost or in the way (experimental).** A writer that is killed before
  it commits an event leaves it in a staged file. A new writer with the same process ID, as in a restarted
  container, met that file: the Go library deleted it and failed one write, and the Python writer failed every write.
  Staged files now have a name that does not repeat, `<seq>.<pid>.<random>.jsonl.staged`.
- **The spool forwarder recovers every complete event a killed writer left (experimental).** It deleted the event when
  another one had taken its number, or when the writer was killed while it moved to another number. It now gives the
  event the next free number, and it keeps a file it cannot read or commit. The old `*.jsonl.tmp` names are still
  recovered. Upgrade the forwarder together with the writers: an older one leaves `*.jsonl.staged` files in the spool,
  unsent, until a newer one runs.
