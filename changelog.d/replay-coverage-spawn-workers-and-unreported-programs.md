---
section: Fixed
---
- A replay no longer reads as fully observed when `multiprocessing` spawn or forkserver
  processes report in next to a started program that did not: those processes are no longer
  counted against it, so `child_processes_network_observed` can be lower than before.
- A replay whose own run starts a program that is not shown to report its file writes now
  reads `not_compared` for files, as the documentation already said.
