---
section: Fixed
---

- **`nova` prints a stored value that holds an emoji code as it is stored.** In tables and messages a
  value such as `agent:x:bot` was shown with `:x:` replaced by a sign, so an id copied from the output
  did not match the record. This applied to almost every command. `--json` output written as plain
  JSON was not affected, and nothing stored was changed.
