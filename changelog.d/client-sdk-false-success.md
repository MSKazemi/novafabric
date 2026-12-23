---
section: Fixed
---

- **The Python client no longer reports a score as submitted when the answer is not a score record.**
  `submit_score` took any `200` as an idempotent replay, so a sign-in page answering `200` looked like
  success. It now raises `NovaFabricAPIError` with code `invalid_response`.
- **The TypeScript SDK no longer follows redirects.** `downloadEvidenceBundle` could return a sign-in
  page as the bundle. A redirect now throws `NovaFabricApiError`, as in the Python client; point
  `baseUrl` at the final URL.
- **`iterateCapsules` in the TypeScript SDK no longer loops forever on a repeated or empty cursor.** A
  repeated cursor throws code `pagination_loop`; an empty one ends the listing.
