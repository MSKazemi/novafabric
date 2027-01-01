---
section: Fixed
---

- **The console disables run actions your sign-in may not do** (experimental). Export and dry-run
  stayed enabled for a `read` sign-in, and replay, redact and delete for a `read` or `operate`
  sign-in; the server then refused. Each now says which scope it needs.
