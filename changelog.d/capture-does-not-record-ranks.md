---
section: Fixed
---

- **The docs no longer say that `nova capture` records a rank.** It writes none of `NOVAFABRIC_GLOBAL_RUN_ID`,
  `NOVAFABRIC_PARENT_RUN_ID`, `NOVAFABRIC_RANK` and `NOVAFABRIC_WORLD_SIZE` to the capsule; only the prototype
  distributed writer does. So `publish_run` has no rank to send for its capsules. The CLI reference also said that the
  Slurm and Kubernetes runners set `NOVAFABRIC_GLOBAL_RUN_ID`; none does. A test now holds the pages to the behaviour.
