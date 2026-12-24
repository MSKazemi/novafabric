---
section: Fixed
---

- **`nova evidence completeness` says when the seal does not verify** (works today). It exited 0 without a
  word over a capsule changed after sealing, and stopped without JSON when `.seal` could not be read. The
  account is still given with exit 0, because it is not a verdict, but stderr now names the broken seal and
  the JSON gets `seal_status` and `seal_reason`, also with `--coverage` and `-o`. See
  [the reference](docs/cli-reference.md#nova-evidence-experimental-v0500-adr-0087).
- **`nova experiment run` reports a score that was not stored once.** The message also appeared on stderr
  before the result, as a log line.
