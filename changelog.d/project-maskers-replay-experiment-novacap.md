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
  stream a masker changed is no longer compared by replay (`not_compared`), and an experiment item
  whose output a masker changed is not scored (`not_scored: masked_output`, in no pass rate). A server
  replay uses the server's own config, never one from a capsule or a request. Framework adapters, the `@agent` decorator and OTLP ingest still run no maskers.
- **Replay loads nothing from the capsule it replays.** A masking config or masker module inside
  the capsule, or a capsule on the import path, refuses the replay. Under bubblewrap,
  `nova replay --hermetic` keeps the working directory's `.novafabric/` read-only (Landlock
  cannot). The server refuses an uploaded capsule whose `run_id` is `.novafabric`.
