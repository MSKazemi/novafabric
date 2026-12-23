---
section: Fixed
---

- **`nova unregister` removes the declared dependency edges with the asset, or removes nothing.**
  A failure deleting them was ignored and reported as success, leaving the edges for the next
  registration of that version to inherit.
- **`nova suggest-register` exits 1 when an accepted registration fails in interactive mode**, as
  `--auto` already did, and an `EDITOR` with arguments (`code --wait`) opens the draft. It was
  reported as not found and the unedited draft was offered for registration.
- **`nova comment add` and `list` on an `asset://` subject work on a new registry** instead of
  failing with a database error.
- **`nova unregister` and `nova approve` no longer exit 1 after succeeding** for a name that
  contains Rich markup such as `[/x]`.
- **`nova eval agent` on an asset with no `spec:` block reports FAIL** instead of crashing.
