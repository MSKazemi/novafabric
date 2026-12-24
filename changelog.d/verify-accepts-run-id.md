---
section: Fixed
---

- **`nova verify` accepts the run id that `nova capture` prints** (experimental, like the
  command), as `nova validate` and `nova replay` do. A path that exists always wins, and a note on
  stderr names the copy that is verified; `--json` gives its path as `capsule_path`. When nothing is
  found, the message says where it looked.
- **`nova validate` and `nova replay` no longer look up `./<name>` or `<name>/` as a run id.** When
  that directory did not exist, the capsule of that name in your store was used instead, so a check
  of an archive that failed to unpack could pass. It is now an error; a plain run id works as before.
