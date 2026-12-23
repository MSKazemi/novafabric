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
  the capsule, or a capsule on the import path, refuses the replay. The server refuses an uploaded
  capsule whose `run_id` is `.novafabric`.
- **A failed masking step no longer leaves unmasked files.** When the masking step itself failed,
  `nova capture` and `nova experiment run` logged it and kept the files with only the built-in
  secret rules applied (releases v0.59.0 to v0.121.0). Those files are now replaced by a
  `withheld — masking failed` line and listed in `redaction-proof.json` (`masker_errors`); the
  workload keeps its exit code. In releases v0.59.0 to v0.107.0 a failure on a single file also
  left that file as it was. Upgrade step: in capsules from those releases, a `masker_errors`
  entry with `masker_id: novafabric.masking.pipeline` marks a file to inspect; a failure of the
  whole step left no entry, only a `masking pipeline failed` line in the capture log.
- **A masker that exits no longer ends the run with unmasked files.** A masker that called
  `sys.exit()` or raised another non-`Exception` could end `nova capture`, a replay or an
  experiment with its files unmasked and the wrong exit code (releases v0.59.0 to v0.121.0). It now fails like any other masker
  error: the value is redacted and recorded, and the workload keeps its exit code. One that exits
  while loading stops the run with exit 2. Ctrl-C is still an interrupt, and a replay interrupted
  while its capsule is written removes the files no masker has read.
