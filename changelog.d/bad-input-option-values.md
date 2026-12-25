---
section: Fixed
---

- **A bad option value is one line of error text, not a traceback (works today).** Found by giving the value
  options of every command, one at a time, a value they cannot use. An argument that is not UTF-8 is refused in one
  `error:` line with exit 2, or shown with its bytes escaped. A path, id or name that looks like terminal markup, such
  as `[/bold]`, is shown as written by the commands that crashed on it, among them `nova insurance`, `nova kg`,
  `nova run show`, `nova retention plan` and `nova mcp scan`.
  `nova incident open` and `nova trend` refuse a date that UTC cannot hold, `nova label protect` a count its store
  cannot hold, `nova server issue-token` and `api-key create` an `--expires-in` of thousands of digits,
  `nova kg build-provenance` an unknown `--format`, and `nova assure-baseline pin` an empty run id.
- **`nova export-blob --dest ""` is refused before anything is written.** It wrote the exported blobs into the working
  directory and then crashed without a manifest.
