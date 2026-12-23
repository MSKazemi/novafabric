---
section: Security
---

- **`nova serve` and server replay read fewer host files.** `nova serve` exact replay and
  the Replay workspace no longer read the entry file a capsule names, so an adapter capsule
  of a script or module is reported as `entry_not_verifiable` there; `nova replay` on the
  command line is unchanged. A server mocked replay looks into the launched program only
  where the sandboxed command itself may read it.
