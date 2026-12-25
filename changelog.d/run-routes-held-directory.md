---
section: Fixed
---

- The `nova serve` routes that show a run, its files and its records now hold the run directory they
  found until they have answered: when the directory is replaced, removed or made a link in the meantime,
  the answer is **409**. The run page lists `inputs/` and `outputs/` from that directory. The RO-Crate and
  evidence exports are not covered by this yet.
