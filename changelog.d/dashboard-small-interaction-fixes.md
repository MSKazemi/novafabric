---
section: Fixed
---
- The dashboard no longer signs you out because one request returned 401: it clears the
  stored connection only when `GET /api/version` refuses the same credential too (or the
  server has no such route).
- The Capture tab's **Open folder** link, a `file://` URL that browsers do not open from
  a page, is now a **Copy path** button.
- Text fields keep a visible outline when focused.
- The cart export confirmation takes focus when it opens and returns it on cancel or
  Escape.
- The command palette reads assets and incidents once per opening, not on every
  keystroke.
