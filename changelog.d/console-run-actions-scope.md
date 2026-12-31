---
section: Fixed
---

- **The console disables run actions your sign-in may not do** (experimental). Export, dry-run,
  replay, redact and delete stayed enabled for a `read` or `operate` sign-in; the server then
  refused. Each now says which scope it needs.
