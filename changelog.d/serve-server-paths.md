---
section: Security
---

- **Only an `admin` credential gets absolute server paths from `nova serve`.** Other scopes now
  get a home-relative path (`~/...`) or, outside the server user's home, the name alone, in the
  runs list, health, doctor, knowledge-graph status, saved views, evidence export, policy and
  infrastructure responses. The default `.serve-token` holds `admin` and sees what it did before.
  The API document no longer calls itself read-only.
