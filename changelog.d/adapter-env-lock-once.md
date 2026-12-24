---
section: Changed
---

- **Framework adapters write a capsule with less CPU time.** The list of installed packages in
  `env.lock` is serialised once per process instead of once per capsule. A Ray Serve receipt took 86 ms
  of CPU time instead of 145 ms on one busy laptop. The files have the same bytes, and every scan and
  disk sync is still done.
