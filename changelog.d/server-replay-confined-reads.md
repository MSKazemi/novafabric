---
section: Security
---

- **A sandboxed or server replay reads only its own working directory when it checks a run.** The file-effects check of `nova replay --hermetic` and of a mocked server replay no longer reads or looks up a path outside that directory, or follows a symbolic link; such a file is reported as not compared. A replay without `--hermetic` compares what it compared before.
- **A server replay no longer reads the entry file an adapter capsule names.** `POST /v0/replays` now refuses a `script` or `module` process invocation as `entry_not_verifiable`, including in `dry_run`. Run `nova replay` on the command line to re-run such a capsule.
