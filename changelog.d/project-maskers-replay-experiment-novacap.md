---
section: Security
---

- **The project's maskers now apply to replay capsules, `nova experiment run` capsules and `novacap`
  runs.** Only `nova capture` read `.novafabric/masking.yaml`, so a value only a custom masker catches
  was stored as it was on these three paths. They now read the same file from the working directory:
  `nova replay --mode mocked` and `--mode intervention` mask the replay capsule and
  `replay_result.yaml`, `nova experiment run` masks every item capsule, and `novacap` runs such a
  directory through `nova capture --no-daemon` instead of the daemon. Upgrade step: a config or masker
  that cannot be loaded now stops these commands with exit 2 before the workload starts; an output
  stream a masker changed is no longer compared by replay (`not_compared`), and `exact_match` scores
  the masked output. Framework adapters, the `@agent` decorator and OTLP ingest still run no maskers.
