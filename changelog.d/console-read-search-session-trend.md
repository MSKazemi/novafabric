---
section: Added
---

- **Five more console read operations (experimental, off by default).** With `nova serve --experimental
  --console-read`, the server also answers what `nova search --json`, `nova session show --json`,
  `nova view show --json`, `nova trend` and `nova mcp card show --json` print, and the Commands tab offers **Run on
  the server** for them. They change nothing and take no path: search does not rebuild the index, a session member is
  looked for in the server's own stores and not at the location the session records, and linked session, view and
  capsule files are not followed. See `docs/api-reference.md`, "Console read operations".
  Below `admin`, the sessions and saved views that these and the session and view lists answer are cleaned of known
  secrets, e-mail addresses and absolute paths that the rules recognise.
