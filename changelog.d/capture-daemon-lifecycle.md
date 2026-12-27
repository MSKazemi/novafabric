---
section: Fixed
---

- **The warm capture daemon no longer loses, hangs or orphans a run.** A daemon started in the
  background could not be interrupted: Ctrl-C on `novacap` ended after 15 seconds without a
  capsule. A stopped or hung daemon made `novacap` wait for ever with the workload not run; it now
  runs the workload directly after 10 seconds, and `nova daemon status` reports `not answering`.
  Two daemons started at once no longer both take the socket, and a socket path that is too long
  is reported in one line instead of a traceback. Restart a running daemon after upgrading: until
  then runs go direct with a `refused the run (bad-op)` warning.
