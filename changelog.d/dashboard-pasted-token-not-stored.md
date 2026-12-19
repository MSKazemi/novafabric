---
section: Security
---

- **The dashboard no longer stores a pasted token in the browser.** The connect form exchanges it
  (`POST /api/session`) for the same cookie session a `nova serve` link opens and keeps only the
  page key; a token already in `localStorage` is removed when the dashboard starts. After the
  session ends (or the browser closes) paste the token again. Where there can be no cookie session,
  for example a dashboard pointed at a server on another origin, the token is held in the page's
  memory only, so a reload asks for it again (experimental).
