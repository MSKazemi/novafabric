---
section: Fixed
---

- **The bundled dashboard and topology pages are revalidated after an upgrade.** `nova serve` now answers every HTML
  page with `Cache-Control: no-cache`, so a browser that kept an old `index.html` asks the server before using it
  instead of requesting hashed files the new release no longer holds. The hashed files are unchanged. The dashboard
  reference gains a compatibility matrix that names the test behind each version pairing.
