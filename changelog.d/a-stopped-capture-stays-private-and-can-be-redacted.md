---
section: Fixed
---

- **A capture that was killed no longer leaves its raw streams readable by others, and
  `nova doctor --recover` redacts them.** While a capture runs, its capsule directory is
  owner-only (`0700`, streams `0600`) when the workload runs as the same user; it gets its usual
  modes once the streams are redacted. `nova doctor --recover` redacts the streams of a killed run
  with the same scanner a finished run uses, leaves alone a run that is still alive (a lock held
  by `nova capture` and its workload, or a process left in the workload's process group; a child
  that starts its own session is not seen), keeps the raw files if a step fails, and leaves the
  capsule incomplete and unsealed with a `recovered.json` note. A run whose workload was in a
  container, pod or batch job, that started on another host, or that an older version started,
  is recovered only with `--legacy`. The next
  `nova capture` only warns and names the command. Until then the evidence, RO-Crate, C2PA and
  compliance exports, `nova graph agent`, `nova kg ingest`, `nova cost estimate` and
  `nova eval offline` refuse such a capture; `nova replay`, `nova diff` and `nova serve` already
  did not open one (they need its manifest). (The last four readers know a killed capture by
  its lock file; one killed by an older version has none.) Capture now also redacts every `*.jsonl` stream
  before it first writes `capsule.yaml`.
  **Limit:** until you run the command, a killed run's secrets are still on disk, readable only
  by their owner. A container, pod or batch job runs as its own user, so for those runners the
  directory keeps its mode. Other tools that read the files directly are not stopped.
