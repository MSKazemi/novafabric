---
section: Fixed
---

- **`--runner pbs` now honours `extra_env`.** It was silently ignored. The values travel in the job script on
  `qsub`'s stdin; the `nova-<run>.pbs` copy kept in the capsule has them masked.
- **A rejected job submission no longer records secrets quoted back by the client.** When `sbatch`, `bsub`,
  `qsub` or `kubectl apply` fails and prints the script or manifest, secret flag values and `extra_env`
  values are masked in the recorded stdout and stderr. A capsule of a failed submission written by an
  earlier version can hold them in `outputs/`; check before sharing it.
