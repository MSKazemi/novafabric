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
- **Loading and running maskers takes no code from the capsule being replayed.** A masking config or
  masker module inside the capsule, or a capsule on the import path, refuses the replay. A module a
  masker imports is not taken from the capsule either while the maskers load or `mask()` runs; a
  masker that tries inside `mask()` fails and its values are withheld. After such a refusal no masker
  is loaded or called again in that process (restart a long-running server). The server refuses an
  uploaded capsule whose `run_id` is `.novafabric`. This protects
  the maskers from the capsule, not from the replayed command: without `--hermetic` that command can
  change the project's masking files.
- **`nova diagnose --intervene` no longer refutes a hypothesis because masking failed.** A re-run
  whose command succeeds but whose capsule could not be masked is now `INCONCLUSIVE`.
- **Recovery and unfinished experiment runs follow the project's maskers.** `nova experiment run`
  withholds the files when a capture cannot finish masking. A run that records that it had no
  maskers is only redacted by `nova doctor --recover`, wherever it is run; for a run with no such
  record, recovery also withholds when its directory's masking config names a masker or cannot be
  read.
- **A dangling or unreadable `.novafabric` or `masking.yaml` now stops `nova capture`.** It exits 2
  before the workload starts, where the capture used to run without maskers. This is deliberate: the
  project asks for masking that cannot be read. Upgrade step: fix or remove the link, or restore read
  access.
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
