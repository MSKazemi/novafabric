---
section: Changed
---

- **`nova replay --hermetic` no longer writes to the directory you run it from** (experimental).
  The replayed command works on a private copy of the working directory, and what it writes is
  discarded after the fidelity check; until now those files reached the host. To keep a replay's
  outputs, run it without `--hermetic`. The result adds `working_directory_mode`,
  `files_written_in_overlay`, `files_removed_in_overlay` and `files_not_copied` to its `hermetic`
  block. A directory with more than 100,000 entries or 2 GiB of files is refused before anything
  runs (`check: workspace`, exit 5). Under the Landlock backend the command runs at the copy's
  path, so a write to an absolute path into the original fails. Server replays are unchanged.
