---
section: Fixed
---

- **A capture daemon that takes no connections no longer blocks a command** (works today). `nova capture`, `novacap` and
  `nova daemon start|stop|status` waited without a limit once the daemon's queue was full. They now wait 10 seconds:
  a capture then runs without the daemon, and `nova daemon` says that it is not answering. A daemon worker no longer
  runs a command whose client gave up before it had sent its streams.
