---
section: Fixed
---

- **`nova backup create` no longer reports legacy legal holds as `absent` when it could not look for
  them.** When the working directory was deleted, the backup is refused and says so: start it again
  in a directory that exists. When a hold location is a link that does not resolve, the set is
  written and its `legacy-holds` row is `skipped` and names the link.
