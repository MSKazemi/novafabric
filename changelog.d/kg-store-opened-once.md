---
section: Fixed
---

- **A process can no longer open one knowledge-graph store twice.** Two open stores on one file damage it,
  and a worker that later opens it once can be killed while closing it. This is now reproduced with stores
  of about 75 MB. `KGStore` refuses the second open with `StoreAlreadyOpenError`. `nova serve` has opened
  the store once per worker since 0.115.0; the change protects programs that use `KGStore` directly. It
  does not repair a store that is damaged already:
  [rebuild it](docs/cli-reference.md#the-graph-in-nova-serve-isolation-and-recovery).
