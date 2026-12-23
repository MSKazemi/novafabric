---
section: Fixed
---

- **`nova export-*` reports print supplied references and text as given.** Bracketed words
  such as `[draft]` were read as terminal markup and left out of the report, and a value
  holding `[/x]` ended the command with a traceback. `--json` output was not affected.
