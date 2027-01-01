---
section: Fixed
---

- **A damaged erasure receipt no longer stops `nova restore` from repeating the other
  crypto-shreds.** A receipt that is not UTF-8, or nested too deeply to parse, now leaves only its
  own record unresolved, and the restore still fails and names it. Before, the replay stopped at that
  file, so the keys of the other shreds stayed in the restored home.
