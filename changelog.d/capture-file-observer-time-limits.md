---
section: Fixed
---

- **`nova capture` no longer loses a time limit that ends while it notes a file your program writes**
  (works today). An exception that a signal handler raised at that moment, such as a limit set with
  `signal.setitimer`, was dropped. It now stops the write, as without capture. It can still be lost
  while Python collects garbage, forks or starts another program.
