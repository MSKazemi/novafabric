---
section: Fixed
---

- **`nova audit-log tail` says which lines it could not read (experimental command, works today).** It left them
  out without a word for the dashboard log, which has no hash chain to break. It now prints the count and the line
  numbers as `export` does, names each line at once with `--follow`, and names a last line that has no line ending yet.
  When the log is rotated or truncated, such a line is streamed if it is a whole entry and reported if it is not.
