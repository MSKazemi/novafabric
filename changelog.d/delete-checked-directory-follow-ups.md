---
section: Fixed
---

- **A retention sweep goes on past a refused capsule folder that can be searched but not read.**
  The item is recorded as `error` (`delete_check_failed`) and the sweep processes the rest.
- **A refused or dry-run retry of an interrupted capsule delete sets aside only the folder it put
  back.** If another folder has taken the capsule's name meanwhile, it stays where it is.
