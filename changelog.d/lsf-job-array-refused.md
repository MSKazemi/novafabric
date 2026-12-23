---
section: Fixed
---

- **The LSF runner refuses a `job_name` containing `[` (works today).** `name[1-5]` submitted a
  job array whose tasks all wrote into one capsule. It is now `failed_setup` before anything is
  submitted, as Slurm arrays are.
