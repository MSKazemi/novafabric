---
section: Added
---

- **`nova diff --cycles` compares two signed assessment cycles from the command line
  (experimental).** It verifies both cycle files and every Evidence Bundle they list under the
  public keys you give, then lists the changes, the gaps and what is unknown, as text or `--json`.
  If anything does not verify, or one of the keys cannot be read, it prints no comparison and exits 2. It is an internal comparison,
  not an audit result or a certification. See
  [Comparing two assessment cycles](docs/assessment-cycle-diff.md).
