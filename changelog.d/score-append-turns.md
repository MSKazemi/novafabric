---
section: Fixed
---

- **Writing one capsule's scores from two places at once no longer adds a record twice.** Score
  submission (`nova score submit`, `novafabric.scores.submit`, both HTTP routes, the MLflow and
  Langfuse imports), `nova eval import-inspect` and `import_eval_archive` now take turns per
  capsule. There is no turn on Windows, on NFS or where the filesystem refuses `flock` on a
  directory, or between two copies of a sealed capsule. While a score is being written, a command
  that changes the capsule's seal is refused and can be run again.
  Over HTTP a submission waits 3 s for its turn and then answers `503` with `Retry-After`;
  the CLI and the SDK wait 60 s.
