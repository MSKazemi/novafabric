---
section: Changed
---

- **Experimental Airflow operators: the read-back behind `ARCHIVED` now asks storage, not memory.**
  Before it computes a capsule's digest, the capture and the check ask Linux to drop its cached copy
  of the capsule's files. It is advice that a file system may not follow. The live check also covers
  the archive states on a real Airflow (`archive-states`). Nothing to change in a DAG.
