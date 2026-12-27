---
section: Fixed
---

- **`nova export-blob --query` no longer leaves out a capsule whose folder is not named after its
  run.** It compared the folder name with the `run_id` in the manifest, so a renamed or restored folder
  was left out of the batch without a message. Each folder is now judged by its own records, and two
  folders that state one `run_id` no longer select each other.
